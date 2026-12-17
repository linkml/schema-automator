# -*- coding: utf-8 -*-

"""Test the module can be imported."""

import unittest
import os

import pytest
from pathlib import Path

from linkml_runtime import SchemaView
from linkml_runtime.linkml_model import SchemaDefinition
from linkml_runtime.utils.compile_python import compile_python

from schema_automator.importers.jsonschema_import_engine import JsonSchemaImportEngine
from linkml_runtime.dumpers import yaml_dumper
from linkml.generators.jsonschemagen import JsonSchemaGenerator
from linkml.generators.pythongen import PythonGenerator

from schema_automator.utils.schemautils import minify_schema, write_schema
from tests import INPUT_DIR, OUTPUT_DIR

#PP = os.path.join(INPUT_DIR, 'phenopackets/phenopackets.schema.json')
#OUTSCHEMA = os.path.join(OUTPUT_DIR, 'phenopackets.yaml')


@pytest.mark.parametrize('js_obj,expected', [
    pytest.param({'type': 'integer', 'minimum': 0, 'maximum': 10}, (0, 10),
                 id='inclusive_integer'),
    pytest.param({'type': 'number', 'minimum': 0.01, 'maximum': 100}, (0.01, 100),
                 id='inclusive_number'),
    # draft-6 and later: exclusive bounds are numbers
    pytest.param({'type': 'integer', 'exclusiveMinimum': 0, 'exclusiveMaximum': 10}, (1, 9),
                 id='exclusive_integer'),
    # the shape pydantic emits for `Field(gt=0, lt=100)` on an int
    pytest.param({'type': 'integer', 'exclusiveMinimum': 0, 'exclusiveMaximum': 100}, (1, 99),
                 id='pydantic_style'),
    # draft-4: exclusive bounds are booleans modifying minimum/maximum
    pytest.param({'type': 'integer', 'minimum': 0, 'maximum': 10,
                  'exclusiveMinimum': True, 'exclusiveMaximum': True}, (1, 9),
                 id='exclusive_integer_draft4'),
    # draft-4: a false flag leaves minimum/maximum inclusive
    pytest.param({'type': 'integer', 'minimum': 0, 'maximum': 10,
                  'exclusiveMinimum': False, 'exclusiveMaximum': False}, (0, 10),
                 id='inclusive_integer_draft4'),
    # where both forms are present the tighter bound wins
    pytest.param({'type': 'integer', 'minimum': 5, 'exclusiveMinimum': 1}, (5, None),
                 id='inclusive_is_tighter'),
    pytest.param({'type': 'integer', 'minimum': 1, 'exclusiveMinimum': 5}, (6, None),
                 id='exclusive_is_tighter'),
    pytest.param({'type': 'integer', 'maximum': 20, 'exclusiveMaximum': 5}, (None, 4),
                 id='exclusive_is_tighter_maximum'),
    # linkml has no exclusive bounds, so a float one is approximated as inclusive
    pytest.param({'type': 'number', 'exclusiveMinimum': 0.0, 'maximum': 1.0}, (0.0, 1.0),
                 id='exclusive_number'),
    pytest.param({'type': 'integer'}, (None, None), id='unconstrained'),
])
def test_numeric_constraints(js_obj, expected):
    """minimum/maximum (and their exclusive variants) become minimum_value/maximum_value."""
    ie = JsonSchemaImportEngine()
    ie.schema = SchemaDefinition(id='https://example.org/test', name='test')
    slot = ie.translate_property(js_obj, 'test_slot')
    assert expected == (slot.minimum_value, slot.maximum_value)


@pytest.mark.parametrize('js_obj,expected', [
    pytest.param({'type': 'string', 'pattern': '^[0-9]{4}$'}, '^[0-9]{4}$', id='pattern'),
    pytest.param({'type': 'string'}, None, id='no_pattern'),
    # a constrained enum still records its pattern
    pytest.param({'type': 'string', 'enum': ['a1', 'b2'], 'pattern': '^[ab][0-9]$'},
                 '^[ab][0-9]$', id='pattern_with_enum'),
    # pattern is a string-only keyword and is ignored elsewhere
    pytest.param({'type': 'integer', 'pattern': '^[0-9]+$'}, None, id='pattern_on_integer'),
])
def test_string_pattern(js_obj, expected):
    """A jsonschema `pattern` becomes the linkml `pattern` on the slot."""
    ie = JsonSchemaImportEngine()
    ie.schema = SchemaDefinition(id='https://example.org/test', name='test')
    slot = ie.translate_property(js_obj, 'test_slot')
    assert expected == slot.pattern


@pytest.mark.parametrize('js_obj,expected_range,expected_multivalued', [
    pytest.param({'type': 'string'}, 'string', None, id='string'),
    pytest.param({'type': 'string', 'format': 'uri-reference'}, 'string', None, id='string_with_format'),
    pytest.param({'type': 'string', 'enum': ['a', 'b']}, 'test_slot_options', None, id='string_enum'),
    pytest.param({'type': ['string', 'null']}, 'string', None, id='nullable_string'),
    pytest.param({'type': ['null', 'integer']}, 'integer', None, id='nullable_integer'),
    pytest.param({'type': 'array', 'items': {'type': 'string'}}, 'string', True, id='array_of_strings'),
    pytest.param({'type': ['array', 'null'], 'items': {'type': ['number', 'null']}}, 'float', True,
                 id='nullable_array_of_nullable_numbers'),
    # more than one non-null type has no single linkml range
    pytest.param({'type': ['string', 'integer']}, None, None, id='several_types'),
])
def test_type_to_range(js_obj, expected_range, expected_multivalued):
    """A jsonschema `type` becomes the slot range, including `string` and nullable types.

    See https://github.com/linkml/schema-automator/issues/135
    """
    ie = JsonSchemaImportEngine()
    ie.schema = SchemaDefinition(id='https://example.org/test', name='test')
    slot = ie.translate_property(js_obj, 'test_slot')
    assert expected_range == slot.range
    assert expected_multivalued == slot.multivalued


class TestJsonSchemaImporter(unittest.TestCase):
    """JSONSchema """

    def _convert(self, fn, suffix='json', path='jsonschema', name=None,
                 root_class_name=None, data_files=[], target_class=None):
        """
        Tests conversion of json-schema to linkml, and tests downstream
        products can be generated

        :param fn:
        :param suffix:
        :param path:
        :param name:
        :param root_class_name:
        :param data_files: note uses yet
        :param target_class:
        :return:
        """
        ie = JsonSchemaImportEngine()
        d = os.path.join(INPUT_DIR, path)
        schema = ie.load(os.path.join(d, f'{fn}.{suffix}'), name=name, format=suffix, root_class_name=root_class_name)
        model_path = os.path.join(OUTPUT_DIR, f'{fn}.yaml')
        write_schema(schema, model_path)
        roundtrip_path = os.path.join(OUTPUT_DIR, f'{fn}.roundtrip.json')
        with open(roundtrip_path, 'w') as stream:
            stream.write(JsonSchemaGenerator(model_path).serialize())
        python_path = os.path.join(OUTPUT_DIR, f'{fn}.py')
        with open(python_path, 'w') as stream:
            stream.write(PythonGenerator(model_path).serialize())
            compile_python(python_path)
        # TODO: test data_files
        return schema

    def test_convert_dosdp(self):
        """Tests conversion of DOSDP JSON Schema.
        Note there is a separate importer for DOSDPs themselves
        """
        schema = self._convert('dosdp_schema', 'yaml',
                               name='dosdp',
                               root_class_name='Pattern',
                               data_files=['OMIM_disease_series_by_gene.yaml'],
                               target_class='')
        #print(yaml_dumper.dumps(schema))
        axiom_type_options = schema.enums['axiom_type_options']
        self.assertIn('equivalentTo', axiom_type_options.permissible_values)
        self.assertIn('axiom_type', schema.slots)
        self.assertIn('PrintfClause', schema.classes)

    def test_convert_vrs(self):
        """Test JSONSchema conversion."""
        schema = self._convert('vrs.schema', 'json')
        #print(yaml_dumper.dumps(schema))
        self.assertIn('SimpleInterval', schema.enums['type_options'].permissible_values)
        self.assertIn('location', schema.slots)
        self.assertEqual('SequenceLocation', schema.slots['location'].range)

    def test_phenopackets(self):
        schema = self._convert('phenopackets.schema', 'json',
                               name='phenopackets',
                               path='phenopackets')
        self.assertIn('VCF', schema.enums['hts_format_options'].permissible_values)
        self.assertIn('age', schema.slots)
        self.assertEqual('Evidence', schema.slots['evidence'].range)
        self.assertTrue(schema.slots['evidence'].multivalued)
        self.assertIn('Age', schema.classes)

    def test_obo_registry(self):
        schema = self._convert('obo_registry.schema', 'json',
                               name='obo_registry',
                               path='.')
        #print(yaml_dumper.dumps(schema))
        self.assertIn('active', schema.enums['activity_status_options'].permissible_values)
        self.assertIn('activity_status', schema.slots)
        self.assertEqual('activity_status_options', schema.slots['activity_status'].range)

    def test_hca_numeric_constraints(self):
        """Bounds on a `number` property survive a full conversion."""
        ie = JsonSchemaImportEngine(use_attributes=True)
        path = Path(INPUT_DIR) / "hca" / "module" / "biomaterial" / "human_specific.json"
        schema = ie.convert(str(path), name="human_specific")
        bmi = schema.classes["HumanSpecific"].attributes["body_mass_index"]
        self.assertEqual("float", bmi.range)
        self.assertEqual(5, bmi.minimum_value)
        self.assertEqual(100, bmi.maximum_value)

    def test_hca_string_pattern(self):
        """A `pattern` survives a full conversion."""
        ie = JsonSchemaImportEngine(use_attributes=True)
        path = Path(INPUT_DIR) / "hca" / "module" / "biomaterial" / "human_specific.json"
        schema = ie.convert(str(path), name="human_specific")
        version = schema.classes["HumanSpecific"].attributes["schema_version"]
        self.assertEqual("^[0-9]{1,}.[0-9]{1,}.[0-9]{1,}$", version.pattern)

    def test_import_hca_project(self):
        """This also tests the ability to import a whole project.

        Note that the following modifications were made:

        - changed 10x to S10x
        - modified links to remove name clashes with classes

            - renamed protocol to protocol_reference
            - renamed supplementary_file to supplementary_file_reference

        """
        ie = JsonSchemaImportEngine(use_attributes=True)
        import_path = Path(INPUT_DIR) / "hca"
        export_path = Path(OUTPUT_DIR) / "hca"
        root_path = ie.import_project(import_path, export_path, name="hca")
        sv = SchemaView(root_path)
        c = sv.get_class("OrganPartOntology")
        ont_slot = c.attributes["ontology"]
        rng = ont_slot.range
        edef = sv.get_enum(rng)
        self.assertEqual(2, len(edef.include))
        self.assertIsNotNone(ont_slot.title)
        jsonschema_str = JsonSchemaGenerator(root_path).serialize()


