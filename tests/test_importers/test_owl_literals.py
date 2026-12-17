"""
Tests that OWL literals are imported as plain text, without language tags or datatypes.

See https://github.com/linkml/schema-automator/issues/125
"""

import pytest

from schema_automator.importers.owl_import_engine import OwlImportEngine

OWL_TEMPLATE = """
Prefix(:=<http://example.org/test#>)
Prefix(rdfs:=<http://www.w3.org/2000/01/rdf-schema#>)
Prefix(xsd:=<http://www.w3.org/2001/XMLSchema#>)

Ontology(<http://example.org/test>
Declaration(Class(:Activity))
Declaration(Class(:Object))
Declaration(DataProperty(:status))
SubClassOf(:Activity :Object)
{axioms}
)
"""


def _convert(tmp_path, axioms: str):
    path = tmp_path / "test.ofn"
    path.write_text(OWL_TEMPLATE.format(axioms=axioms))
    return OwlImportEngine().convert(str(path), name="test")


@pytest.mark.parametrize(
    "literal",
    [
        '"An Object representing some form of Action that has been taken"@en',
        '"An Object representing some form of Action that has been taken"^^xsd:string',
        '"An Object representing some form of Action that has been taken"',
    ],
)
def test_annotation_literal_is_plain_text(tmp_path, literal):
    """Comments and definitions keep only the text of the literal."""
    schema = _convert(
        tmp_path,
        f"AnnotationAssertion(rdfs:comment :Activity {literal})\n"
        f"AnnotationAssertion(:definition :Activity {literal})",
    )
    activity = schema.classes["Activity"]
    expected = "An Object representing some form of Action that has been taken"
    assert activity["comments"] == [expected]
    assert activity["description"] == expected


@pytest.mark.parametrize(
    "literal",
    ['"done"@en', '"done"^^xsd:string', '"done"'],
)
def test_data_has_value_literal_is_plain_text(tmp_path, literal):
    """equals_string from DataHasValue keeps only the text of the literal."""
    schema = _convert(tmp_path, f"SubClassOf(:Activity DataHasValue(:status {literal}))")
    assert schema.classes["Activity"]["slot_usage"]["status"]["equals_string"] == "done"


def test_empty_annotation_literal_is_skipped(tmp_path):
    """An empty literal such as ""@en adds no comment."""
    schema = _convert(
        tmp_path,
        'AnnotationAssertion(rdfs:comment :Activity ""@en)\n'
        'AnnotationAssertion(rdfs:comment :Activity "A comment"@en)',
    )
    assert schema.classes["Activity"]["comments"] == ["A comment"]
