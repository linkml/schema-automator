"""Tests for the TypeDB importer."""

import json
import os
import uuid
from pathlib import Path

import pytest
from click.testing import CliRunner
from linkml_runtime import SchemaView
from linkml_runtime.dumpers import yaml_dumper

from schema_automator.cli import main
from schema_automator.importers.typedb.connection_string import (
    DEFAULT_PORT,
    ConnectionStringError,
    parse_connection_string,
)
from schema_automator.importers.typedb.typeql_schema import TypeQLParseError, parse_typeql_schema
from schema_automator.importers.typedb_import_engine import TypeDBImportEngine, card_to_slot_properties
from tests import INPUT_DIR
from tests.test_importers.typedb_compare import schema_differences

TYPEDB_DIR = Path(INPUT_DIR) / "typedb"
ROUNDTRIP_SCHEMA = TYPEDB_DIR / "roundtrip.yaml"
LIBRARY_TQL = TYPEDB_DIR / "library.tql"


def import_text(text: str, **kwargs) -> SchemaView:
    return SchemaView(yaml_dumper.dumps(TypeDBImportEngine(**kwargs).convert_text(text, name="test")))


def gen_typedb(schema) -> str:
    generator = pytest.importorskip("linkml.generators.typedbgen")
    # The generator older linkml releases ship predates the conventions the importer inverts.
    pytest.importorskip("linkml.generators.typedb.naming", reason="needs a linkml whose gen-typedb has typedb.naming")
    return generator.TypeDBGenerator(schema).serialize()


# ---------------------------------------------------------------------------- parsing


def test_parses_server_canonical_form():
    tq = parse_typeql_schema(
        """define
attribute name @doc("a \\"quoted\\" name\\n"),
 value string;
entity person @abstract,
  owns name @card(1..1),
  plays friendship:friend;
relation friendship,
  relates friend @card(0..2);
"""
    )
    assert tq.types["name"].annotations.doc == 'a "quoted" name\n'
    assert tq.types["person"].annotations.abstract
    assert tq.types["person"].owns[0].annotations.card == (1, 1)
    assert tq.types["friendship"].relates[0].annotations.card == (0, 2)


def test_parses_gen_typedb_layout():
    tq = parse_typeql_schema(
        """# a comment
define
  attribute code, value string;
  entity thing, owns code @card(1) @regex("^[A-Z]\\d+$");
  relation part_of, relates part_of @card(1), relates thing @card(1);
  relation part_of_thing sub part_of,
      relates thing_thing as thing @card(1..);
"""
    )
    owns = tq.types["thing"].owns[0]
    assert owns.annotations.card == (1, 1)
    assert owns.annotations.regex == "^[A-Z]\\d+$"
    narrowing = tq.types["part_of_thing"]
    assert narrowing.sup == "part_of"
    assert narrowing.relates[0].specializes == "thing"
    assert narrowing.relates[0].annotations.card == (1, None)


def test_parses_structs_functions_and_ranges():
    tq = parse_typeql_schema(LIBRARY_TQL.read_text())
    assert tq.functions == ["books_by"]
    assert [(f.name, f.optional) for f in tq.structs["postal-address"].fields] == [
        ("street", False),
        ("city", False),
        ("postcode", True),
    ]
    assert tq.types["page-count"].value_annotations.range == ("1", None)
    assert tq.types["genre"].value_annotations.values == ["fiction", "non-fiction", "poetry"]


def test_parses_what_the_server_writes_back():
    """``library.server.tql`` is the server's rendering of ``library.tql``."""
    assert schema_differences(LIBRARY_TQL.read_text(), (TYPEDB_DIR / "library.server.tql").read_text()) == []


def test_rejects_data_queries():
    with pytest.raises(TypeQLParseError, match="only define queries"):
        parse_typeql_schema("match $x isa person;")


def test_rejects_undeclared_types():
    with pytest.raises(TypeQLParseError, match="never declared"):
        parse_typeql_schema("define person owns name;")


@pytest.mark.parametrize(
    "card,expected",
    [
        (None, {}),
        ((0, 1), {}),
        ((1, 1), {"required": True}),
        ((0, None), {"multivalued": True}),
        ((1, None), {"required": True, "multivalued": True}),
        ((3, None), {"required": True, "multivalued": True, "minimum_cardinality": 3}),
        ((2, 2), {"required": True, "multivalued": True, "exact_cardinality": 2}),
        ((0, 10), {"multivalued": True, "maximum_cardinality": 10}),
    ],
)
def test_card_to_slot_properties(card, expected):
    assert card_to_slot_properties(card) == expected


# ---------------------------------------------------------------------------- generic mapping


def test_maps_a_hand_written_schema():
    sv = import_text(LIBRARY_TQL.read_text())
    assert sv.get_class("book").is_a == "item"
    assert sv.get_class("item").abstract
    assert sv.induced_slot("book-id", "book").identifier
    assert sv.induced_slot("title", "book").required
    assert sv.induced_slot("isbn", "book").pattern == "^[0-9-]{10,17}$"
    assert sv.induced_slot("page-count", "book").minimum_value == 1
    assert sv.get_enum(sv.induced_slot("genre", "book").range).permissible_values.keys() == {
        "fiction",
        "non-fiction",
        "poetry",
    }
    tag = sv.induced_slot("tag", "book")
    assert (tag.multivalued, tag.maximum_cardinality) == (True, 10)
    assert list(sv.get_class("book").unique_keys) == ["book_isbn_key"]


def test_value_types():
    sv = import_text(LIBRARY_TQL.read_text())
    assert sv.get_slot("price").range == "decimal"
    assert sv.get_slot("published").range == "date"
    assert sv.get_slot("borrowed-at").range == "datetime"
    assert sv.get_type("duration").uri == "xsd:duration"
    assert sv.get_slot("loan-period").range == "duration"
    address = sv.get_slot("address")
    assert (address.range, address.inlined) == ("postal-address", True)
    assert sv.induced_slot("postcode", "postal-address").required is not True


def test_relations_map_to_relationship_classes():
    sv = import_text(LIBRARY_TQL.read_text())
    authorship = sv.get_class("authorship")
    assert authorship.represents_relationship
    author = sv.induced_slot("author", "authorship")
    assert (author.range, author.required, author.multivalued) == ("person", True, True)
    assert sv.induced_slot("work", "authorship").range == "book"
    assert sv.get_slot("premium-member").is_a == "member"


def test_role_played_by_unrelated_types_gets_a_mixin():
    sv = import_text(
        """define
entity cat, plays ownership:pet;
entity dog, plays ownership:pet;
relation ownership, relates pet;
"""
    )
    mixin = sv.induced_slot("pet", "ownership").range
    assert sv.get_class(mixin).mixin
    assert mixin in sv.get_class("cat").mixins and mixin in sv.get_class("dog").mixins


def test_functions_are_skipped_with_a_warning(caplog):
    TypeDBImportEngine().convert_text(LIBRARY_TQL.read_text())
    assert "books_by" in caplog.text


def test_container_class():
    sv = SchemaView(
        yaml_dumper.dumps(TypeDBImportEngine(container_class="Library").convert_text(LIBRARY_TQL.read_text()))
    )
    container = sv.get_class("Library")
    assert container.tree_root
    assert "book" in container.attributes and "item" not in container.attributes


# ---------------------------------------------------------------------------- gen-typedb conventions

GENERATED = """define
attribute type_attr, value string;
attribute id, value string;
entity Thing, owns id @key, owns type_attr,
    plays part_of:part_of @card(0..), plays part_of:Thing, plays located_in:Thing;
entity Place, sub Thing, plays located_in:located_in @card(0..1);
entity City, sub Place, plays located_in_City:Place_Thing;
relation part_of, relates part_of @card(1..1), relates Thing @card(1..1);
relation located_in, relates located_in @card(1..1), relates Thing @card(1..1);
relation located_in_City sub located_in, relates Place_Thing as Thing @card(1..1);
"""


def test_slot_relations_map_to_slots():
    sv = import_text(GENERATED)
    assert sv.get_class("part_of") is None
    part_of = sv.induced_slot("part_of", "Thing")
    assert (part_of.range, part_of.multivalued) == ("Thing", True)
    assert "located_in" in sv.get_class("Place").slots


def test_narrowing_maps_to_slot_usage():
    sv = import_text(GENERATED)
    assert sv.get_class("City").slot_usage["located_in"].range == "Place"


def test_reserved_labels_get_their_names_back():
    sv = import_text(GENERATED)
    assert "type" in sv.get_class("Thing").slots


def test_open_card_beside_a_sub_attribute_maps_to_multivalued():
    """TypeDB counts subtypes against the parent's card, so the parent takes many values."""
    sv = import_text(
        """define
attribute name, value string;
attribute nickname, sub name;
entity person, owns name @card(0..);
entity pet, sub person, owns nickname;
"""
    )
    assert sv.induced_slot("name", "person").multivalued
    assert "nickname" in sv.get_class("pet").slots


# ---------------------------------------------------------------------------- round trips


def round_trip(schema) -> tuple[str, str, object, object]:
    """Return gen-typedb's TypeQL for ``schema``, the TypeQL regenerated from its import, and both imports."""
    first = gen_typedb(schema)
    imported = TypeDBImportEngine().convert_text(first, name="rt")
    second = gen_typedb(yaml_dumper.dumps(imported))
    reimported = TypeDBImportEngine().convert_text(second, name="rt")
    return first, second, imported, reimported


def test_gen_typedb_output_is_a_fixed_point():
    first, second, _, _ = round_trip(str(ROUNDTRIP_SCHEMA))
    assert schema_differences(first, second) == []


def test_import_is_stable_on_regenerated_typeql():
    _, _, imported, reimported = round_trip(str(ROUNDTRIP_SCHEMA))
    sv1, sv2 = SchemaView(yaml_dumper.dumps(imported)), SchemaView(yaml_dumper.dumps(reimported))
    for cls in sv1.all_classes():
        assert {s.name: s.range for s in sv1.class_induced_slots(cls)} == {
            s.name: s.range for s in sv2.class_induced_slots(cls)
        }


def test_round_trip_recovers_the_source_shape():
    _, _, imported, _ = round_trip(str(ROUNDTRIP_SCHEMA))
    sv = SchemaView(yaml_dumper.dumps(imported))
    assert sv.get_slot("knows").is_a == "related_to"
    assert sv.get_class("Employee").slot_usage["located_in"].range == "City"
    assert sv.get_class("Agent").mixin and "Agent" in sv.get_class("Person").mixins
    assert sv.induced_slot("member_of", "Person").range == "Agent"
    # TypeDB counts sub-attributes against a parent's card, so these map to declared, multivalued slots.
    assert "adjusted_p_value" in sv.get_class("Association").slots
    assert sv.induced_slot("measured_value", "Measurement").multivalued
    assert "type" in sv.get_class("Thing").slots


def test_regenerated_typeql_parses_back_identically():
    tq = gen_typedb(str(ROUNDTRIP_SCHEMA))
    assert schema_differences(tq, tq) == []


# ---------------------------------------------------------------------------- vendored naming


def test_vendored_naming_matches_upstream():
    """Fix with ``make sync-typedb-naming``."""
    upstream = pytest.importorskip(
        "linkml.generators.typedb.naming", reason="requires a linkml that owns the upstream naming rules"
    )
    from schema_automator.importers.typedb import naming as vendored

    marker = "# >>> BEGIN VENDORED CONTENT >>>\n"
    vendored_text = Path(vendored.__file__).read_text()
    assert marker in vendored_text, "vendored file lost its provenance marker"
    assert vendored_text.split(marker, 1)[1] == Path(upstream.__file__).read_text()


# ---------------------------------------------------------------------------- CLI


def test_cli_imports_a_file(tmp_path):
    out = tmp_path / "library.yaml"
    result = CliRunner().invoke(main, ["import-typedb", str(LIBRARY_TQL), "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert SchemaView(str(out)).schema.name == "library"


def test_cli_rejects_a_malformed_connection_string():
    result = CliRunner().invoke(main, ["import-typedb", "typedb://admin:password@localhost:1729/db"])
    assert result.exit_code != 0
    assert "http:// or https://" in str(result.exception)


# ---------------------------------------------------------------------------- live server

LIVE_CONNECTION = os.environ.get("TYPEDB_TEST_CONNECTION")


@pytest.mark.skipif(not LIVE_CONNECTION, reason="set TYPEDB_TEST_CONNECTION to a connection string to run")
def test_imports_a_live_database():
    driver_module = pytest.importorskip("typedb.driver")
    from schema_automator.importers.typedb_import_engine import fetch_database_schema, open_driver

    name = f"schemauto-typedb-test-{uuid.uuid4().hex[:8]}"
    connection_string = f"{LIVE_CONNECTION.split('?')[0].rstrip('/')}/{name}"
    driver = open_driver(parse_connection_string(connection_string))
    try:
        driver.databases.create(name)
        with driver.transaction(name, driver_module.TransactionType.SCHEMA) as tx:
            tx.query(LIBRARY_TQL.read_text()).resolve()
            tx.commit()
        server_form = fetch_database_schema(connection_string)
        schema = TypeDBImportEngine().convert_database(connection_string)
        assert schema.name == name.replace("-", "_")
        assert schema_differences(LIBRARY_TQL.read_text(), server_form) == []
        assert "book" in schema.classes
    finally:
        if driver.databases.contains(name):
            driver.databases.get(name).delete()
        driver.close()


# ---------------------------------------------------------------------------- connection strings

CONNECTION_STRING_VECTORS = TYPEDB_DIR / "connection-string-vectors.json"


@pytest.mark.parametrize(
    "vector", json.loads(CONNECTION_STRING_VECTORS.read_text())["vectors"], ids=lambda v: v["name"]
)
def test_connection_string_conformance(vector):
    """Parse as typedb-driver does; the vectors are copied from its tool/test."""
    expect = vector.get("expect")
    if expect is None:
        with pytest.raises(ConnectionStringError):
            parse_connection_string(vector["connection_string"])
        return
    parsed = parse_connection_string(vector["connection_string"])
    port = str(DEFAULT_PORT)
    if "direct" in expect:
        addresses = [a.replace("{port}", port) for a in expect["direct"]]
    else:
        addresses = {k.replace("{port}", port): v.replace("{port}", port) for k, v in expect["translated"].items()}
    assert (parsed.username, parsed.password, parsed.tls, parsed.addresses) == (
        expect["username"],
        expect["password"],
        expect["tls"],
        addresses,
    )


def test_connection_string_names_the_database():
    parsed = parse_connection_string("typedb://admin:pw@https://x.cluster.typedb.com:80/library?name=dev")
    assert (parsed.database, parsed.name) == ("library", "dev")


def test_connection_string_without_a_database_is_refused():
    from schema_automator.importers.typedb_import_engine import fetch_database_schema

    with pytest.raises(ValueError, match="names no database"):
        fetch_database_schema("typedb://admin:pw@https://x.cluster.typedb.com:80/?name=dev")
