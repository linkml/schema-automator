"""
Command Line Interface to Schema Automator
-----------------------------

"""
import logging
import os
from pathlib import Path

import click


import pandas as pd

import yaml
from linkml_runtime.linkml_model import SchemaDefinition
from oaklib.selector import get_implementation_from_shorthand

from schema_automator.annotators.jsonld_annotator import JsonLdAnnotator
from schema_automator.importers.frictionless_import_engine import FrictionlessImportEngine
from schema_automator.annotators import llm_annotator
from schema_automator.annotators.schema_annotator import SchemaAnnotator
from schema_automator.generalizers.csv_data_generalizer import CsvDataGeneralizer
from schema_automator.generalizers.generalizer import DEFAULT_CLASS_NAME, DEFAULT_SCHEMA_NAME
from schema_automator.generalizers.pandas_generalizer import PandasDataGeneralizer
from schema_automator.importers.cadsr_import_engine import CADSRImportEngine
from schema_automator.importers.dosdp_import_engine import DOSDPImportEngine
from schema_automator.importers.eml_import_engine import EmlImportEngine
from schema_automator.generalizers.json_instance_generalizer import JsonDataGeneralizer
from schema_automator.importers.jsonschema_import_engine import JsonSchemaImportEngine
from schema_automator.importers.kwalify_import_engine import KwalifyImportEngine
from schema_automator.importers.owl_import_engine import OwlImportEngine
from schema_automator.generalizers.rdf_data_generalizer import RdfDataGeneralizer
from schema_automator.importers.rdfs_import_engine import RdfsImportEngine
from schema_automator.importers.shacl_import_engine import ShaclImportEngine
from schema_automator.importers.sql_import_engine import SqlImportEngine
from schema_automator.importers.typedb_import_engine import TypeDBImportEngine
from schema_automator.importers.xsd_import_engine import XsdImportEngine
from schema_automator.utils.schemautils import write_schema
from schema_automator import __version__

input_option = click.option(
    "-i",
    "--input",
    help="path to input file"
)
output_option = click.option(
    "-o",
    "--output",
    help="path to output file or directory."
)
schema_name_option = click.option(
    '--schema-name',
    '-n',
    default=DEFAULT_SCHEMA_NAME,
    show_default=True,
    help='Schema name')
schema_id_option = click.option(
    '--schema-id',
    help='Schema id')
annotator_option = click.option(
    '--annotator',
    '-A',
    help='name of annotator to use for auto-annotating results. Must be an OAK selector')
use_attributes_option = click.option(
    "--use-attributes/--no-use-attributes",
    help="If true, use attributes over slots/slot_usage"
)
column_separator_option = click.option('--column-separator', '-s', default='\t', help='separator')

# generalizer options

downcase_header_option = click.option('--downcase-header/--no-downcase-header', default=False, help='if true make headers lowercase')
snakecase_header_option = click.option('--snakecase-header/--no-snakecase-header', default=False, help='if true make headers snakecase')
infer_foreign_keys_option = click.option('--infer-foreign-keys/--no-infer-foreign-keys', default=False, help='infer ranges/foreign keys')
infer_optional_option = click.option('--infer-optional/--no-infer-optional', default=False, help='mark slots as not required when columns have null or empty values (ignored in pandera mode)')
infer_mixed_types_option = click.option('--infer-mixed-types/--no-infer-mixed-types', default=False, help='use any_of to represent columns with mixed types')
infer_enum_from_integers_option = click.option('--infer-enum-from-integers/--no-infer-enum-from-integers', default=False, help='treat low-cardinality integer columns as enum candidates')
enum_columns_option = click.option('--enum-columns', '-E', multiple=True, help='column(s) that is forced to be an enum')
enum_mask_columns_option = click.option('--enum-mask-columns', multiple=True, help='column(s) that are excluded from being enums')
max_enum_size_option = click.option('--max-enum-size', default=50, help='do not create an enum if more than max distinct members')
enum_threshold_option = click.option('--enum-threshold', default=0.1, help='if the number of distinct values / rows is less than this, do not make an enum')


@click.group()
@click.option("-v", "--verbose",
              count=True,
              help="Set the level of verbosity")
@click.option("-q", "--quiet",
              help="Silence all diagnostics")
@click.version_option(__version__, "-V", "--version")
def main(verbose: int, quiet: bool):
    """Run the LinkML Schema Automator Command Line.

    A subcommand must be passed, for example:

        schemauto SUBCOMMAND [OPTIONS] ARGUMENTS

    To see logging or debugging info, the verbosity
    flag should be specified BEFORE the subcommand:

        schemauto -vv SUBCOMMAND [OPTIONS] ARGUMENTS
    """
    logger = logging.getLogger()
    if verbose >= 2:
        logger.setLevel(logging.DEBUG)
    elif verbose == 1:
        logger.setLevel(logging.INFO)
    else:
        logger.setLevel(logging.WARNING)
    if quiet:
        logger.setLevel(logging.ERROR)
    logging.info(f"Log level={verbose}")


@main.command()
@click.argument('tsvfile')  # input TSV (must have column headers
@output_option
@schema_name_option
@annotator_option
@click.option('--class-name', '-c', default=DEFAULT_CLASS_NAME, help='Core class name in schema')
@column_separator_option
@downcase_header_option
@snakecase_header_option
@enum_columns_option
@enum_threshold_option
@max_enum_size_option
@infer_optional_option
@infer_mixed_types_option
@infer_enum_from_integers_option
@click.option('--data-dictionary-row-count',
              type=click.INT,
              help='rows that provide metadata about columns')
@click.option('--data-dictionary',
              type=click.Path(exists=True, dir_okay=False),
              multiple=True,
              help='Path to a canonical data dictionary YAML/JSON to enrich the inferred schema with declared metadata (descriptions, labels, codes, units, semantic URIs). Pass multiple times to overlay several DDs in order. See schema_automator/metamodels/data_dictionary.yaml for the format.')
@click.option('--robot/--no-robot', default=False, help='set if the TSV is a ROBOT template')
@click.option('--pandera/--no-pandera', default=False, help='set to use panderas as inference engine')
def generalize_tsv(tsvfile, output, class_name, schema_name, pandera: bool, annotator, data_dictionary, **kwargs):
    """
    Generalizes from a single TSV file to a single-class schema

    See :ref:`generalizers` for more on the generalization framework

    Example:

        ``schemauto generalize-tsv --class-name Person --schema-name PersonInfo my/data/persons.tsv``
    """
    kwargs = {k:v for k, v in kwargs.items() if v is not None}
    if pandera:
        ie = PandasDataGeneralizer(**kwargs)
    else:
        ie = CsvDataGeneralizer(**kwargs)
    schema = ie.convert(tsvfile, class_name=class_name, schema_name=schema_name)
    if data_dictionary:
        from schema_automator.enrichers import enrich_with_data_dictionary
        for dd_path in data_dictionary:
            with open(dd_path) as f:
                dd = yaml.safe_load(f)
            enrich_with_data_dictionary(schema, dd)
    if annotator:
        impl = get_implementation_from_shorthand(annotator)
        sa = SchemaAnnotator(impl)
        schema = sa.annotate_schema(schema)
    write_schema(schema, output)


@main.command()
@click.argument('tsvfiles', nargs=-1)  # input TSV (must have column headers
@output_option
@schema_name_option
@column_separator_option
@downcase_header_option
@snakecase_header_option
@enum_columns_option
@enum_threshold_option
@max_enum_size_option
@infer_optional_option
@infer_mixed_types_option
@infer_enum_from_integers_option
@click.option('--data-dictionary',
              type=click.Path(exists=True, dir_okay=False),
              multiple=True,
              help='Path to a canonical data dictionary YAML/JSON to enrich the inferred schema with declared metadata. Pass multiple times to overlay several DDs against the multi-class schema; each DD is applied globally by slot name. See schema_automator/metamodels/data_dictionary.yaml for the format.')
@click.option('--robot/--no-robot', default=False, help='set if the TSV is a ROBOT template')
def generalize_tsvs(tsvfiles, output, schema_name, data_dictionary, **kwargs):
    """
    Generalizes from a multiple TSV files to a multi-class schema

    See :ref:`generalizers` for more on the generalization framework

    This uses CsvDataGeneralizer.convert_multiple

    Example:

        ``schemauto generalize-tsvs --class-name Person --schema-name PersonInfo my/data/*.tsv``
    """
    ie = CsvDataGeneralizer(**kwargs)
    schema = ie.convert_multiple(tsvfiles, schema_name=schema_name)
    if data_dictionary:
        from schema_automator.enrichers import enrich_with_data_dictionary
        for dd_path in data_dictionary:
            with open(dd_path) as f:
                dd = yaml.safe_load(f)
            enrich_with_data_dictionary(schema, dd)
    write_schema(schema, output)


@main.command()
@click.argument('url')  # input TSV (must have column headers
@output_option
@schema_name_option
@column_separator_option
@downcase_header_option
@snakecase_header_option
@enum_columns_option
@enum_threshold_option
@max_enum_size_option
@infer_optional_option
@infer_mixed_types_option
@infer_enum_from_integers_option
@click.option('--class-name', '-c', default=DEFAULT_CLASS_NAME, help='Core class name in schema')
@click.option('--pandera/--no-pandera', default=False, help='set to use panderas as inference engine')
@click.option('--data-output', help='Path to file of downloaded data')
@click.option('--table-number',
              type=int,
              default=0,
              show_default=True,
              help='If URL has multiple tables, use this one (zero-based)')
def generalize_htmltable(url, output, class_name, schema_name, pandera: bool,
                         table_number: int, data_output,
                         **kwargs):
    """
    Generalizes from a table parsed from a URL

    Uses pandas/beautiful soup.

    Note: if the website cannot be accessed directly, you can download the HTML
    and pass in an argument of the form file:///absolute/path/to/file.html
    """
    dfs = pd.read_html(url)
    logging.info(f"{url} has {len(dfs)} tables")
    df = dfs[table_number]
    if data_output:
        df.to_csv(data_output, index=False, sep="\t")
    if pandera:
        ge = PandasDataGeneralizer(**kwargs)
    else:
        ge = CsvDataGeneralizer(**kwargs)
    schema = ge.convert_from_dataframe(df, class_name=class_name, schema_name=schema_name)
    write_schema(schema, output)


@main.command()
@click.argument('dpfiles', nargs=-1) ## input DOSDPs
@output_option
@schema_name_option
@click.option('--range-as-enums/--no-range-as-enums',
              default=True,
              help="Model range ontology classes as enums")
def import_dosdps(dpfiles, output, **args):
    """
    Imports DOSDP pattern YAML to a LinkML schema

    See :ref:`importers` for more on the importers framework

    Example:

        ``schemauto import-dosdps --range-as-enums patterns/*.yaml -o my-schema.yaml``
    """
    ie = DOSDPImportEngine()
    schema = ie.convert(dpfiles, **args)
    write_schema(schema, output)


@main.command()
@click.argument('db')
@output_option
@schema_name_option
def import_sql(db, output, **args):
    """
    Imports a schema by introspecting a relational database

    See :ref:`importers` for more on the importers framework
    """
    ie = SqlImportEngine()
    schema = ie.convert(db, **args)
    write_schema(schema, output)


@main.command()
@click.argument('input', required=False)
@output_option
@click.option('--schema-name', '-n', help='Schema name; defaults to the file stem or database name')
@schema_id_option
@click.option('--database', '-d', help='Read the schema of this live TypeDB database instead of a file')
@click.option('--address', default='127.0.0.1:1729', show_default=True, help='TypeDB server address')
@click.option('--username', default='admin', show_default=True, envvar='TYPEDB_USERNAME', help='TypeDB username')
@click.option('--password', default='password', envvar='TYPEDB_PASSWORD',
              help='TypeDB password; prefer the TYPEDB_PASSWORD environment variable')
@click.option('--tls/--no-tls', default=None, help='Connect with TLS; on by default for https:// addresses')
@click.option('--round-trip/--no-round-trip', default=None,
              help="Map gen-typedb's conventions back to LinkML; by default, on if the schema looks generated by it")
@click.option('--container-class', help='Add a tree_root class of this name with a slot per concrete class')
def import_typedb(input, output, schema_name, schema_id, database, address, username, password, tls,
                  round_trip, container_class):
    """
    Imports a TypeDB 3.x schema, from a TypeQL file or a live database

    INPUT is a .tql file of define queries. Give --database instead to read the schema of a
    live database. Schemas written by LinkML's gen-typedb are mapped back to their LinkML form.

    See :ref:`importers` for more on the importers framework
    """
    if bool(input) == bool(database):
        raise click.UsageError('Give either INPUT or --database')
    ie = TypeDBImportEngine(round_trip=round_trip, container_class=container_class)
    if database:
        schema = ie.convert_database(database, address=address, username=username, password=password, tls=tls,
                                     name=schema_name, model_uri=schema_id)
    else:
        schema = ie.convert(input, name=schema_name, model_uri=schema_id)
    write_schema(schema, output)


@main.command()
@click.argument('input')
@output_option
@schema_name_option
@click.option('--container-class-name', default='Container', help="name of root class")
@click.option('--format', '-f', default='json', help="json or yaml (or json.gz or yaml.gz) or frontmatter")
@click.option('--enum-columns', '-E', multiple=True, help='column(s) that is forced to be an enum')
@click.option('--enum-mask-columns', multiple=True, help='column(s) that are excluded from being enums')
@click.option('--max-enum-size', default=50, help='do not create an enum if more than max distinct members')
@click.option('--enum-threshold', default=0.1, help='if the number of distinct values / rows is less than this, do not make an enum')
@click.option('--omit-null/--no-omit-null', default=False, help="if true, ignore null values")
@click.option('--inlined-map', multiple=True, help="SLOT_NAME.KEY pairs indicating which slots are inlined as dict")
@click.option('--depluralize/--no-depluralized',
              default=True,
              show_default=True,
              help="Auto-depluralize class names to singular form")
def generalize_json(input, output, schema_name, depluralize: bool, format, omit_null, inlined_map, **kwargs):
    """
    Generalizes from a JSON file to a schema

    See :ref:`generalizers` for more on the generalization framework

    Example:

        ``schemauto generalize-json my/data/persons.json -o my.yaml``
    """
    ie = JsonDataGeneralizer(omit_null=omit_null, depluralize_class_names=depluralize)
    if inlined_map:
        ie.inline_as_dict_slot_keys = dict([tuple(x.split(".")) for x in inlined_map])
    schema = ie.convert(input, format=format, **kwargs)
    write_schema(schema, output)


@main.command()
@click.argument('input')
@output_option
@schema_name_option
@click.option('--container-class-name', default='Container', help="name of root class")
@click.option('--enum-columns', '-E', multiple=True, help='column(s) that is forced to be an enum')
@click.option('--enum-mask-columns', multiple=True, help='column(s) that are excluded from being enums')
@click.option('--max-enum-size', default=50, help='do not create an enum if more than max distinct members')
@click.option('--enum-threshold', default=0.1, help='if the number of distinct values / rows is less than this, do not make an enum')
@click.option('--omit-null/--no-omit-null', default=False, help="if true, ignore null values")
def generalize_toml(input, output, schema_name, omit_null, **kwargs):
    """
    Generalizes from a TOML file to a schema

    See :ref:`generalizers` for more on the generalization framework

    Example:

        ``schemauto generalize-toml my/data/conf.toml -o my.yaml``
    """
    ie = JsonDataGeneralizer(omit_null=omit_null)
    schema = ie.convert(input, format='toml', **kwargs)
    write_schema(schema, output)


@main.command()
@click.argument('input')
@output_option
@schema_name_option
@use_attributes_option
@click.option(
    "--is-openapi/--no-is-openapi",
    default=False,
    show_default=True,
    help="If true, use OpenAPI schema style"
)
@click.option("--import-project/--no-import-project",
              help="If true, then the input path should be a directory with multiple schema files")
@click.option('--format', '-f', default='json', help='JSON Schema format - yaml or json')
def import_json_schema(input, output, import_project: bool, schema_name, format, **kwargs):
    """
    Imports from JSON Schema to LinkML

    See :ref:`importers` for more on the importer framework

    Example:

        ``schemauto import-json-schema my/schema/personinfo.schema.json``
    """
    ie = JsonSchemaImportEngine(**kwargs)
    if not import_project:
        schema = ie.convert(input, name=schema_name, format=format)
        write_schema(schema, output)
    else:
        if output is None:
            raise ValueError(f"You must pass an export directory with --output")
        ie.import_project(input, output, name=schema_name, format=format)


@main.command()
@click.argument('input')
@output_option
@schema_name_option
@use_attributes_option
def import_kwalify(input, output, schema_name, **kwargs):
    """
    Imports from Kwalify Schema to LinkML

    See :ref:`importers` for more on the importer framework

    Example:

        ``schemauto import-kwalify my/schema/personinfo.kwalify.yaml``
    """
    ie = KwalifyImportEngine(**kwargs)
    schema = ie.convert(input, name=schema_name)
    write_schema(schema, output)

@main.command()
@click.argument('input')
@output_option
@schema_name_option
@schema_id_option
def import_frictionless(input, output, schema_name, schema_id, **kwargs):
    """
    Imports from Frictionless data package to LinkML

    See :ref:`importers` for more on the importer framework

    Example:

        ``schemauto import-frictionless cfde.package.json``
    """
    ie = FrictionlessImportEngine(**kwargs)
    schema = ie.convert(input, name=schema_name, id=schema_id)
    write_schema(schema, output)


@main.command()
@output_option
@schema_name_option
@schema_id_option
@click.argument('input')
def import_cadsr(input, output, schema_name, schema_id, **kwargs):
    """
    Imports from CADSR CDE JSON API output to LinkML

    See :ref:`importers` for more on the importer framework

    Example:

        ``schemauto import-cadsr "cdes/*.json"``
    """
    ie = CADSRImportEngine()
    paths = [str(gf.absolute())  for gf in Path().glob(input) if gf.is_file()]
    schema = ie.convert(paths, name=schema_name, id=schema_id)
    write_schema(schema, output)


@main.command()
@click.argument('input')
@output_option
@schema_name_option
@click.option('--identifier', '-I', help="Slot to use as identifier")
@click.option('--model-uri', help="Model URI prefix")
@click.option('--output', '-o', help="Path to saved yaml schema")
def import_owl(input, output, **args):
    """
    Import an OWL ontology to LinkML

    Note:
         - this works best for "schema-style" ontologies
         - input must be in functional syntax

    See :ref:`importers` for more on the importer framework

    For a list of caveats on LinkML to OWL mapping, see:

    - https://linkml.io/linkml/generators/owl.html

    Example:

        ``schemauto import-owl prov.ofn -o my.yaml``
    """
    sie = OwlImportEngine()
    schema = sie.convert(input, **args)
    write_schema(schema, output)


@main.command()
@click.argument('input')
@output_option
@schema_name_option
@click.option('--format', '-f',
              default='turtle',
              help="Input format, eg. turtle")
@click.option('--identifier', '-I', help="Slot to use as identifier")
@click.option('--model-uri', help="Model URI prefix")
@click.option('--metamodel-mappings',
              help="Path to metamodel mappings YAML dictionary")
@click.option('--output', '-o', help="Path to saved yaml schema")
def import_rdfs(input: str, output: str, metamodel_mappings: str, schema_name: str, **args):
    """
    Import an RDFS schema to LinkML

    Example:

        schemauto import-rdfs prov.rdfs.ttl -o prov.yaml
    """
    mappings_obj = None
    if metamodel_mappings:
        with open(metamodel_mappings) as f:
            mappings_obj = yaml.safe_load(f)
    sie = RdfsImportEngine(initial_metamodel_mappings=mappings_obj)
    schema = sie.convert(input, name=schema_name, **args)
    write_schema(schema, output)

@main.command()
@click.argument('input')
@output_option
@schema_name_option
@click.option('--output', '-o', help="Path to saved yaml schema")
@click.option('--preserve-casing', is_flag=True, default=False,
              help="Keep original XSD element/attribute casing for slot names instead of lowercasing the first letter")
def import_xsd(input: str, output: str, **kwargs):
    """
    Import an XML Schema Definition Language (XSD) schema to LinkML

    Example:

        schemauto import-xsd schema.xml -o prov.yaml
    """
    engine = XsdImportEngine()
    schema = engine.convert(input, **kwargs)
    write_schema(schema, output)


@main.command()
@click.argument('input')
@output_option
# Not schema_name_option: its DEFAULT_SCHEMA_NAME default would always win
# over the packageId this importer derives the name from.
@click.option(
    '--schema-name',
    '-n',
    default=None,
    help='Schema name [default: the EML packageId]')
@schema_id_option
def import_eml(input: str, output: str, schema_name, schema_id, **kwargs):
    """
    Import an Ecological Metadata Language (EML) XML document to LinkML.

    Each <dataTable> in the EML document becomes a LinkML class; each
    <attribute> becomes a slot. The measurementScale variant
    (nominal/ordinal/interval/ratio/dateTime) dispatches to the
    appropriate LinkML range (string, integer, or float).

    The schema name and id default to the EML packageId; --schema-name
    and --schema-id override them.

    Example:

        schemauto import-eml dataset.eml -o dataset.yaml
    """
    engine = EmlImportEngine()
    schema = engine.convert(input, name=schema_name, id=schema_id)
    write_schema(schema, output)

@main.command()
@click.argument('shaclfile')
@output_option
@schema_name_option
@click.option('--format', '-f',
              default='turtle',
              show_default=True,
              help="RDF input format, eg. turtle, xml, json-ld")
@click.option('--default-prefix',
              help="Prefix treated as the schema's own namespace")
@click.option('--model-uri',
              help="Namespace for --default-prefix, if the graph does not declare it")
@click.option('--identifier',
              help="Add an identifier slot of this name to root classes. SHACL models "
                   "no notion of identity, so this is opt-in")
@click.option('--enum-root',
              help="Class whose rdfs:subClassOf tree is imported as enumerations, for "
                   "ontologies that pun class and instance to model enums, "
                   "eg. s223:EnumerationKind")
@click.option('--mode',
              type=click.Choice(['auto', 'target-class', 'implicit']),
              default='auto',
              show_default=True,
              help="How shapes relate to classes: target-class when a shape names its "
                   "class with sh:targetClass, implicit when the shape is itself the "
                   "class, auto to decide by majority")
def import_shacl(shaclfile, output, schema_name, **args):
    """
    Import a SHACL shapes graph to LinkML

    Both conventions for relating shapes to classes are supported: sh:targetClass,
    and implicit-class where the shape is itself the class.

    Example:

        schemauto import-shacl mymodel.shacl.ttl -o mymodel.yaml

        schemauto import-shacl 223p.ttl --default-prefix s223 \
            --model-uri http://data.ashrae.org/standard223# \
            --enum-root s223:EnumerationKind --identifier id -o s223.yaml
    """
    sie = ShaclImportEngine()
    schema = sie.convert(shaclfile, name=schema_name, **args)
    write_schema(schema, output)

@main.command()
@click.argument('rdffile')
@output_option
@click.option('--dir', '-d', required=True)
def generalize_rdf(rdffile, dir, output, **args):
    """
    Generalizes from an RDF file to a schema

    See :ref:`generalizers` for more on the generalization framework

    The input must be in turtle

    Example:

        ``schemauto generalize-rdf my/data/persons.ttl``
    """
    sie = RdfDataGeneralizer()
    if not os.path.exists(dir):
        os.makedirs(dir)
    schema_dict = sie.convert(rdffile, dir=dir, format='ttl')
    write_schema(schema_dict, output)


@main.command()
@click.argument('schema')
@click.option('--curie-only/--no-curie-only',
              default=False,
              show_default=True,
              help="if set, only use results that are mapped to CURIEs")
@click.option('--input',
              '-i',
              help="OAK input ontology selector")
@output_option
def annotate_schema(schema: str, input: str, output: str, **kwargs):
    """
    Annotate all elements of a schema.

    This uses OAK (https://incatools.github.io/ontology-access-kit),
    and you can provide any OAK backend that supports text annotation.
    
    At this time, the best choice is likely the bioportal backend
    
    Example:
    
        ``schemauto annotate-schema -i bioportal: my-schema.yaml -o annotated.yaml``
        
    This will require you setting the API key via OAK - see OAK docs.
        
    You can specify a specific ontology
    
        ``schemauto annotate-schema -i bioportal:ncbitaxon my-schema.yaml -o annotated.yaml``

    In future OAK will support a much wider variety of annotators including:
    
       - OLS
       - SciSpacy
       - NLTK
       - OGER

    To see all possible selectors, see the OAK docs:
    
      - https://incatools.github.io/ontology-access-kit/selectors.html
    """
    impl = get_implementation_from_shorthand(input)
    annr = SchemaAnnotator(impl, **kwargs)
    schema = annr.annotate_schema(schema)
    write_schema(schema, output)

@main.command()
#@main.command()
@click.argument('schema')
@click.option('--input', '-i', help="OAK input ontology selector")
@click.option('--annotate/--no-annotate', default=True, help="If true, annotate the schema")
@output_option
def enrich_using_ontology(schema: str, input: str, output: str, annotate: bool, **args):
    """
    Enrich a schema using an ontology.

    Here, "enrich" means copying over metadata from the ontology to the schema.
    For example, if the schema has a class "Gene" that is mapped to a SO class for "gene",
    then calling this command will copy the SO class definition to the schema class.

    This will use OAK to add additional metadata using uris and mappings in the schema.

    See the OAK docs for options for which annotators to use; examples include:

     - bioportal:   # (include the colon) any ontology in bioportal

     - bioportal:umls   # a specific ontology in bioportal

     - my.obo       # any local OBO file

     - sqlite:obo:cl   # a specific OBO file or semsql registered ontology

    For example, if your schema has a class with a mapping to a SO class,
    then the definition of that will be copied to the class description.

    Example:

        ``schemauto enrich-using-ontology -i bioportal: my-schema.yaml -o my-enriched.yaml``

    If your schema has no mappings you can use --annotate to add them

    Example:

        ``schemauto enrich-using-ontology -i so.obo --annotate my-schema.yaml -o my-enriched.yaml --annotate``
    """
    impl = get_implementation_from_shorthand(input)
    annr = SchemaAnnotator(impl)
    logging.info(f"Enriching: {schema}")
    if annotate:
        schema = annr.annotate_schema(schema)
    schema = annr.enrich(schema)
    write_schema(schema, output)


@main.command()
@click.option('--model', '-m', help="Name of model")
@output_option
@click.argument('schema')
def enrich_using_llm(schema: str, model: str, output: str, **args):
    """
    Enrich a schema using an LLM.

    Example:

        schemauto enrich-using-llm -m gpt-4-turbo my-schema.yaml -o my-enriched.yaml

    This will enrich the schema by adding missing description fields. In future
    other enrichments may be possible.

    Note for this to work, you will need to have LLM installed as an extra.

    Example:

        ``pip install schema-automator[llm]``

    """
    logging.info(f"Enriching: {schema}")
    schema = llm_annotator.enrich_using_llm(schema, model)
    write_schema(schema, output)


@main.command()
@click.argument('schema')
@output_option
def annotate_using_jsonld(schema: str, output: str, **args):
    """
    Annotates a schema using a Json-LD context file
    """
    annr = JsonLdAnnotator()
    schemadef = SchemaDefinition(schema)
    annr.annotate_schema(schemadef)
    write_schema(schemadef, output)


@main.command()
@click.argument('input_path', metavar='INPUT')
@output_option
@click.option(
    '--reverse/--no-reverse',
    default=False,
    help='Reverse direction: read a canonical DD and emit a Frictionless Table Schema. Default reads Frictionless and emits DD.',
)
@click.option(
    '--from-package/--from-schema',
    default=False,
    help='Treat input as a full Frictionless Data Package (datapackage.json) and extract the first resource\'s schema. Default treats input as a standalone Table Schema.',
)
def adapt_frictionless(input_path: str, output: str, reverse: bool, from_package: bool):
    """
    Translate between Frictionless Table Schema and the canonical
    schema-automator data dictionary format.

    INPUT is a path to a JSON or YAML file. By default the input is a
    Frictionless Table Schema and the output is a canonical data
    dictionary (YAML). With --reverse, the input is a data dictionary
    and the output is a Frictionless Table Schema (JSON).
    """
    import json
    from schema_automator.adapters.frictionless import (
        dd_to_frictionless,
        frictionless_to_dd,
    )

    with open(input_path) as f:
        data = yaml.safe_load(f)

    if from_package and not reverse:
        resources = data.get('resources') or []
        if not resources:
            raise click.ClickException(f'No resources found in package {input_path}')
        data = resources[0].get('schema')
        if not data:
            raise click.ClickException(
                f'First resource in {input_path} has no schema block'
            )

    if reverse:
        result = dd_to_frictionless(data)
        out_text = json.dumps(result, indent=2)
    else:
        result = frictionless_to_dd(data)
        out_text = yaml.safe_dump(result, sort_keys=False, allow_unicode=True)

    if output:
        with open(output, 'w') as f:
            f.write(out_text)
    else:
        click.echo(out_text)


@main.command()
@click.argument('data_dict_path', metavar='DATA_DICT_XML')
@click.option(
    '--var-report',
    'var_report_path',
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help='Optional path to the matching var_report.xml. Provides empirical min/max for numeric variables and the calculated_type fallback used when the data_dict <type> element is empty or ambiguous.',
)
@output_option
@click.option(
    '--tsv/--yaml',
    default=False,
    help='Output format. Default is YAML (lossless structured codes). --tsv emits the canonical DD TSV serialization grammar.',
)
def adapt_dbgap(data_dict_path: str, var_report_path: str | None, output: str, tsv: bool):
    """
    Translate a dbGaP variable digest (data_dict.xml, optionally with the
    matching var_report.xml) into the canonical schema-automator data
    dictionary format.

    DATA_DICT_XML is the path to a dbGaP *.data_dict.xml file. The
    optional --var-report enriches the output with empirical signals
    (numeric min/max, calculated_type fallback). Output defaults to
    YAML on stdout; --tsv emits the canonical TSV serialization;
    -o writes to a file.
    """
    from schema_automator.adapters.codes import serialize_codes
    from schema_automator.adapters.dbgap import dbgap_to_dd

    dd = dbgap_to_dd(data_dict_path, var_report_path)

    if tsv:
        columns = [
            'name', 'type', 'description', 'codes',
            'unit', 'min', 'max', 'uri',
        ]
        lines = ['\t'.join(columns)]
        for entry in dd.get('entries', []):
            row = []
            for col in columns:
                v = entry.get(col, '')
                if col == 'codes' and isinstance(v, list):
                    v = serialize_codes(v)
                row.append(str(v) if v is not None else '')
            lines.append('\t'.join(row))
        out_text = '\n'.join(lines) + '\n'
    else:
        out_text = yaml.safe_dump(dd, sort_keys=False, allow_unicode=True)

    if output:
        with open(output, 'w') as f:
            f.write(out_text)
    else:
        click.echo(out_text)


@main.command()
@click.argument('input_path', metavar='INPUT')
@output_option
@click.option(
    '--reverse/--no-reverse',
    default=False,
    help='Reverse direction: read a canonical DD and emit a REDCap data dictionary CSV. Default reads REDCap CSV and emits DD.',
)
def adapt_redcap(input_path: str, output: str, reverse: bool):
    """
    Translate between a REDCap data dictionary CSV and the canonical
    schema-automator data dictionary format.

    INPUT is a path to a REDCap data dictionary CSV (default direction)
    or a canonical DD YAML/JSON file (--reverse). Default output is the
    canonical DD as YAML; with --reverse the output is a REDCap CSV.
    """
    import io
    import sys

    from schema_automator.adapters.redcap import (
        dd_to_redcap,
        load_redcap_csv,
        redcap_to_dd,
    )
    from schema_automator.adapters.redcap.adapter import (
        dump_redcap_csv,
        write_redcap_csv,
    )

    if reverse:
        with open(input_path) as f:
            dd = yaml.safe_load(f)
        result = dd_to_redcap(dd)
        if output:
            write_redcap_csv(result, output)
        else:
            buf = io.StringIO()
            dump_redcap_csv(result, buf)
            sys.stdout.write(buf.getvalue())
    else:
        source = load_redcap_csv(input_path)
        dd = redcap_to_dd(source)
        out_text = yaml.safe_dump(dd, sort_keys=False, allow_unicode=True)
        if output:
            with open(output, 'w') as f:
                f.write(out_text)
        else:
            click.echo(out_text)


@main.command()
@click.argument('schema_path', metavar='SCHEMA')
@click.option(
    '--class',
    'class_name',
    default=None,
    help='Project just this class. Omit to project all concrete classes (batch mode; requires -o to be a directory).',
)
@output_option
@click.option(
    '--tsv/--yaml',
    default=False,
    help='Output format. Default is YAML (lossless structured codes). --tsv emits the canonical DD TSV serialization grammar.',
)
def extract_dd(schema_path: str, class_name: str | None, output: str, tsv: bool):
    """
    Project a LinkML schema into the canonical data dictionary format.

    SCHEMA is a path to a LinkML schema (including importer output:
    XSD, JSON Schema, OWL, RDFS, SQL DDL, EML). Each class becomes a
    data dictionary; each slot becomes an entry.

    With --class, projects that one class to stdout (or -o). Without it,
    projects every concrete class in batch mode, writing one
    ``<schema-name>.<class>.dd.{yaml,tsv}`` per class into the -o directory.
    """
    from linkml_runtime.utils.schemaview import SchemaView

    from schema_automator.utils.extract_dd import (
        dd_to_tsv,
        projectable_classes,
        schema_to_dd,
    )

    sv = SchemaView(schema_path)

    def render(dd: dict) -> str:
        if tsv:
            return dd_to_tsv(dd)
        return yaml.safe_dump(dd, sort_keys=False, allow_unicode=True)

    if class_name:
        out_text = render(schema_to_dd(sv, class_name))
        if output:
            Path(output).parent.mkdir(parents=True, exist_ok=True)
            with open(output, 'w') as f:
                f.write(out_text)
        else:
            click.echo(out_text)
        return

    if not output:
        raise click.ClickException(
            "batch mode (no --class) requires -o <directory> to write one DD per class"
        )
    os.makedirs(output, exist_ok=True)
    ext = 'tsv' if tsv else 'yaml'
    schema_id = sv.schema.name or 'schema'
    classes = projectable_classes(sv)
    for cname in classes:
        dd = schema_to_dd(sv, cname)
        out_path = os.path.join(output, f"{schema_id}.{cname}.dd.{ext}")
        with open(out_path, 'w') as f:
            f.write(render(dd))
    click.echo(f"Wrote {len(classes)} data dictionaries to {output}")


@main.command()
@click.option('--schema', '-s',
              required=True,
              type=click.Path(exists=True, dir_okay=False),
              help='Path to a LinkML schema YAML to enrich (typically produced by generalize-tsv/generalize-tsvs).')
@click.option('--data-dictionary', '-d',
              type=click.Path(exists=True, dir_okay=False),
              multiple=True,
              required=True,
              help='Path to a canonical data dictionary YAML/JSON. Pass multiple times to overlay several DDs in order; each is applied globally by slot name. See schema_automator/metamodels/data_dictionary.yaml for the format.')
@output_option
def enrich(schema: str, data_dictionary: tuple[str, ...], output: str):
    """
    Enrich a LinkML schema with one or more canonical data dictionaries.

    Each DD is overlaid against the schema by slot name: descriptions,
    labels (→ slot title), semantic URIs (→ slot_uri), units, codes,
    min/max, required, multivalued, and patterns flow from the DD into
    the schema. Conflicts (type mismatch, undeclared codes in data,
    DD codes inference can't verify) are logged as warnings.

    Multi-DD: DDs apply in the order given; later DDs see metadata
    already written by earlier ones. Matching is by global slot name —
    no per-class targeting yet. See issue #192.

    Example:

        ``schemauto enrich -s inferred.yaml -d subject.dd.yaml -d sample.dd.yaml -o enriched.yaml``
    """
    from linkml_runtime.loaders import yaml_loader
    from linkml_runtime.linkml_model import SchemaDefinition
    from schema_automator.enrichers import enrich_with_data_dictionary

    with open(schema) as f:
        sch = yaml_loader.load(f.read(), SchemaDefinition)
    for dd_path in data_dictionary:
        with open(dd_path) as f:
            dd = yaml.safe_load(f)
        enrich_with_data_dictionary(sch, dd)
    write_schema(sch, output)


if __name__ == "__main__":
    main()
