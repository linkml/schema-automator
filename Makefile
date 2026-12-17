RUN = uv run
MODELS = cadsr frictionless

.PHONY: all clean test all-docs sphinx-html check-dependencies sync-typedb-naming check-typedb-naming

all: clean test


test:
	$(RUN) pytest tests/

schema_automator/metamodels/%.py: schema_automator/metamodels/%.yaml
	$(RUN) gen-python $< > $@.tmp && mv $@.tmp $@

check-dependencies:
	$(RUN) deptry schema_automator --known-first-party schema_automator

# Update the vendored copy of linkml's TypeDB naming rules (needs a linkml that ships them)
sync-typedb-naming:
	$(RUN) python scripts/sync_typedb_naming.py

check-typedb-naming:
	$(RUN) python scripts/sync_typedb_naming.py --check

########################
#### Metamodel docs ####
########################

all-docs: $(patsubst %,docs-%,$(MODELS))

docs-dosdp: schema_automator/metamodels/dosdp/dosdp_linkml.yaml
	$(RUN) gen-doc -d docs/metamodels/dosdp $<

docs-%: schema_automator/metamodels/%.yaml
	$(RUN) gen-doc -d docs/metamodels/$* $<

sphinx-%:
	cd docs && $(RUN) make $*
.PHONY: sphinx-%
