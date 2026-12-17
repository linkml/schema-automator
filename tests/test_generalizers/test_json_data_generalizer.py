# -*- coding: utf-8 -*-

"""Test the module can be imported."""

import unittest
import os
from linkml_runtime.utils.schemaview import SchemaView

from schema_automator.generalizers.json_instance_generalizer import JsonDataGeneralizer
from linkml.generators.yamlgen import YAMLGenerator

from schema_automator.utils.schemautils import write_schema
from tests import INPUT_DIR, OUTPUT_DIR

IN = os.path.join(INPUT_DIR, 'synonymizer.yaml')
IN_GOLD = os.path.join(INPUT_DIR, 'neon-in-gold.json.gz')
OUTSCHEMA = os.path.join(OUTPUT_DIR, 'syn-schema.yaml')
OUTSCHEMA_ENHANCED = os.path.join(OUTPUT_DIR, 'syn-schema2.yaml')
OUTSCHEMA_GOLD = os.path.join(OUTPUT_DIR, 'neon-in-gold-inf.yaml')


class TestJsonDataGeneralizer(unittest.TestCase):
    """Tests ability to generalize from JSON instance data to a LinkML schema """

    def test_from_json(self):
        """Test inference of a schema from JSON instance data (small example)."""
        ie = JsonDataGeneralizer()
        schema = ie.convert(IN, format='yaml')
        write_schema(schema, OUTSCHEMA)
        s = YAMLGenerator(OUTSCHEMA).serialize()
        with open(OUTSCHEMA_ENHANCED, 'w') as stream:
            stream.write(s)
        sv = SchemaView(OUTSCHEMA)
        assert 'NewSynonym' in sv.get_enum(sv.induced_slot('type', 'Rules').range).permissible_values


    def test_gold_neon(self):
        """Test inference of a schema from JSON instance data (GOLD API example)."""
        ie = JsonDataGeneralizer()
        ie.omit_null = True
        BIOSAMPLE = 'Biosample'
        schema = ie.convert(IN_GOLD, format='json.gz', container_class_name=BIOSAMPLE)
        write_schema(schema, OUTSCHEMA_GOLD)
        sv = SchemaView(OUTSCHEMA_GOLD)
        assert BIOSAMPLE in sv.all_classes()
        habitat_slot = sv.induced_slot('habitat', BIOSAMPLE)
        assert 'Mixed forest soil' in sv.get_enum(habitat_slot.range).permissible_values
        assert 'latitude' in sv.get_class(BIOSAMPLE).slots
        # omit null
        assert 'hostGender' not in sv.get_class(BIOSAMPLE).slots

    def test_depluralize(self):
        """Ensures class names are depluralized"""
        data = {
            "persons": [
                {"name": "a"},
                {"name": "b"},
            ],
            "major_companies": [
                {"name": "a"},
                {"name": "b"},
            ]
        }
        ie = JsonDataGeneralizer(depluralize_class_names=True)
        schema = ie.convert(data)
        write_schema(schema)
        self.assertEqual("Person", schema.slots["persons"].range)
        self.assertEqual("MajorCompany", schema.slots["major_companies"].range)

    def test_inlined(self):
        """
        Ensures that default inlined-as-dict maps can be passed
        """
        data = {
            "persons": {
                "P1": {"name": "a"},
                "P2": {"name": "b"},
            },
            "prefixmap": {
                "foo": "bar"
            }
        }
        ie = JsonDataGeneralizer(depluralize_class_names=True,
                                 inline_as_dict_slot_keys={"persons": "id", "prefixmap": "prefix"})
        schema = ie.convert(data)
        write_schema(schema)
        self.assertCountEqual(["name", "id"], schema.classes["Person"].slots)
        self.assertCountEqual(["persons", "prefixmap"], schema.classes["Container"].slots)
        self.assertTrue(schema.slots["prefix"].identifier)
        self.assertTrue(schema.slots["id"].identifier)
        self.assertTrue(schema.slots["persons"].multivalued)
        self.assertEqual("Person", schema.slots["persons"].range)
        self.assertEqual("Prefixmap", schema.slots["prefixmap"].range)
        self.assertTrue(schema.classes["Container"].tree_root)

    def test_nested_lists(self):
        """
        Ensures that lists of lists are generalized as multivalued slots
        over the inner values, instead of failing with an unhashable list.

        See https://github.com/linkml/schema-automator/issues/85
        """
        data = {
            "works": [
                {"title": "a", "date-parts": [[2011, 9, 29]]},
                {"title": "b", "date-parts": [[2012, 1, 2], [2013]]},
            ],
            "authors": [[{"name": "x"}], [{"name": "y"}]],
        }
        ie = JsonDataGeneralizer()
        schema = ie.convert(data)
        date_parts = schema.slots["date-parts"]
        self.assertEqual("integer", date_parts.range)
        self.assertTrue(date_parts.multivalued)
        self.assertEqual("7", date_parts.annotations["num_distinct_values"].value)
        authors = schema.slots["authors"]
        self.assertEqual("Authors", authors.range)
        self.assertTrue(authors.multivalued)
        self.assertCountEqual(["name"], schema.classes["Authors"].slots)
