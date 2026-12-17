"""Import a TypeDB 3.x schema as a LinkML schema; ``gen-typedb`` output maps back to its source LinkML."""

import logging
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional, Union

from linkml_runtime.linkml_model import (
    ClassDefinition,
    EnumDefinition,
    PermissibleValue,
    SchemaDefinition,
    SlotDefinition,
    TypeDefinition,
)
from linkml_runtime.linkml_model.meta import UniqueKey
from linkml_runtime.utils.formatutils import camelcase, underscore
from linkml_runtime.utils.schema_builder import SchemaBuilder

from schema_automator.importers.import_engine import ImportEngine
from schema_automator.importers.typedb.naming import TYPEDB_RESERVED
from schema_automator.importers.typedb.typeql_schema import (
    Annotations,
    TypeDef,
    TypeQLSchema,
    parse_typeql_schema,
)

logger = logging.getLogger(__name__)

VALUE_TYPE_RANGES = {
    "string": "string",
    "integer": "integer",
    "double": "double",
    "decimal": "decimal",
    "boolean": "boolean",
    "date": "date",
    "datetime": "datetime",
    "datetime-tz": "datetime",
    "duration": "duration",
}

BOOLEAN_KEYS = {"required", "multivalued", "identifier"}

# Slot properties that can sit on the slot or on a class's slot_usage, with their defaults.
HOISTABLE = {
    "range": None,
    "required": None,
    "multivalued": None,
    "exact_cardinality": None,
    "minimum_cardinality": None,
    "maximum_cardinality": None,
    "identifier": None,
    "pattern": None,
    "minimum_value": None,
    "maximum_value": None,
}


def card_to_slot_properties(card: Optional[tuple[int, Optional[int]]]) -> dict[str, Any]:
    """Return the LinkML slot properties for a ``@card``, where ``None`` is the ``0..1`` default."""
    if card is None:
        return {}
    lo, hi = card
    props: dict[str, Any] = {}
    if hi == 1:
        if lo >= 1:
            props["required"] = True
        return props
    props["multivalued"] = True
    if lo >= 1:
        props["required"] = True
    if hi is None:
        if lo > 1:
            props["minimum_cardinality"] = lo
    elif lo == hi:
        props["exact_cardinality"] = lo
    else:
        if lo > 0:
            props["minimum_cardinality"] = lo
        props["maximum_cardinality"] = hi
    return props


def _is_set(value: Any) -> bool:
    return value is not None and value is not False


def _bound(text: Optional[str], value_type: Optional[str]) -> Union[int, float, str, None]:
    if text is None:
        return None
    raw = text[:-3] if text.endswith("dec") else text
    if value_type in ("integer", "double", "decimal"):
        try:
            number = Decimal(raw)
        except InvalidOperation:
            return text
        return int(number) if number == number.to_integral_value() else float(number)
    return text


@dataclass
class _SlotRelation:
    """A binary relation ``gen-typedb`` made from a class-ranged slot."""

    relation: str
    slot: str
    owning_role: str
    played_role: str
    parent: Optional[str] = None
    range_hint: Optional[str] = None


@dataclass
class _Narrowing:
    """A sub-relation ``gen-typedb`` made for a ``slot_usage`` narrowing of a slot's range."""

    relation: str
    base: str
    narrowing_class: str
    role: str
    range_hint: str


@dataclass
class _Mapper:
    """Builds the LinkML elements for one parsed TypeQL schema."""

    tq: TypeQLSchema
    round_trip: Optional[bool] = None
    slot_relations: dict[str, _SlotRelation] = field(default_factory=dict)
    narrowings: dict[str, _Narrowing] = field(default_factory=dict)
    relationship_classes: list[str] = field(default_factory=list)
    classes: dict[str, ClassDefinition] = field(default_factory=dict)
    slots: dict[str, SlotDefinition] = field(default_factory=dict)
    link_ranges: dict[str, Optional[str]] = field(default_factory=dict)
    enums: dict[str, EnumDefinition] = field(default_factory=dict)
    types: dict[str, TypeDefinition] = field(default_factory=dict)
    uses: dict[str, list[tuple[str, dict[str, Any]]]] = field(default_factory=dict)
    implied_uses: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    attr_slot_names: dict[str, str] = field(default_factory=dict)
    role_slot_names: dict[tuple[str, str], str] = field(default_factory=dict)
    usages: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    domain_players: dict[str, list[tuple[str, dict[str, Any]]]] = field(default_factory=dict)
    attr_owns: list[tuple[str, str, dict[str, Any], Optional[tuple[int, Optional[int]]]]] = field(default_factory=list)

    # ------------------------------------------------------------------ hierarchy

    @property
    def defs(self) -> dict[str, TypeDef]:
        return self.tq.types

    def ancestors(self, label: str) -> list[str]:
        result, cur = [], self.defs[label].sup
        while cur and cur in self.defs and cur not in result:
            result.append(cur)
            cur = self.defs[cur].sup
        return result

    def subtree(self, label: str) -> list[str]:
        """Return ``label`` and every type below it."""
        return [t for t in self.defs if t == label or label in self.ancestors(t)]

    def by_depth(self, kind: str) -> list[str]:
        return sorted((t.label for t in self.tq.of_kind(kind)), key=lambda lb: len(self.ancestors(lb)))

    def players(self, relation: str, role: str) -> list[str]:
        """Return the types that declare ``plays relation:role`` themselves."""
        return [t.label for t in self.defs.values() if any(p.relation == relation and p.role == role for p in t.plays)]

    def plays_of(self, label: str, relation: str, role: str):
        return next((p for p in self.defs[label].plays if p.relation == relation and p.role == role), None)

    def owned(self, label: str) -> set[str]:
        """Return the attributes ``label`` owns, inherited ones included."""
        result: set[str] = set()
        for t in [label, *self.ancestors(label)]:
            result.update(o.attribute for o in self.defs[t].owns)
        return result

    # ------------------------------------------------------------------ naming

    def unmangle(self, label: str, suffixes: tuple[str, ...]) -> str:
        """Undo the suffix ``gen-typedb`` adds to a label that is a reserved word or collides with a type."""
        if self.round_trip is False:
            return label
        for suffix in suffixes:
            stem = label[: -len(suffix)]
            if label.endswith(suffix) and stem and (stem in TYPEDB_RESERVED or stem in self.defs):
                return stem
        return label

    def unique_element_name(self, wanted: str) -> str:
        taken = set(self.defs) | set(self.tq.structs) | set(self.enums) | set(self.types) | set(self.classes)
        name, n = wanted, 2
        while name in taken:
            name, n = f"{wanted}{n}", n + 1
        return name

    # ------------------------------------------------------------------ relations

    def classify_relations(self) -> None:
        demoted: set[str] = set()
        while True:
            self.slot_relations, self.narrowings, self.relationship_classes = {}, {}, []
            for label in self.by_depth("relation"):
                t = self.defs[label]
                sr = None
                if self.round_trip is not False and label not in demoted:
                    sr = self.as_root_slot_relation(t) or self.as_sub_slot_relation(t)
                if sr:
                    self.slot_relations[label] = sr
                    continue
                narrowing = self.as_narrowing(t) if label not in demoted else None
                if narrowing:
                    self.narrowings[label] = narrowing
                else:
                    self.relationship_classes.append(label)
            # A slot relation with a subtype that stays a relation can't collapse.
            newly = {
                self.defs[r].sup
                for r in self.relationship_classes
                if self.defs[r].sup in self.slot_relations or self.defs[r].sup in self.narrowings
            }
            if not newly:
                return
            demoted |= newly

    def is_link_relation(self, t: TypeDef) -> bool:
        """Return True if ``t`` has the shape of every relation ``gen-typedb`` makes from a slot."""
        return (
            not t.annotations.abstract
            and not t.owns
            and not t.plays
            and all(r.annotations.card == (1, 1) and not r.ordered for r in t.relates)
        )

    def owners_carry_card(self, relation: str, owning: str, played: Optional[str]) -> bool:
        owners_ok = all(self.plays_of(p, relation, owning).annotations.card for p in self.players(relation, owning))
        targets_ok = played is None or all(
            self.plays_of(p, relation, played).annotations.card is None for p in self.players(relation, played)
        )
        return owners_ok and targets_ok

    def as_root_slot_relation(self, t: TypeDef) -> Optional[_SlotRelation]:
        if t.sup or len(t.relates) != 2 or not self.is_link_relation(t):
            return None
        if any(r.specializes for r in t.relates):
            return None
        roles = [r.role for r in t.relates]
        owning = [r for r in roles if t.label in (r, f"{r}_rel")]
        if len(owning) != 1:
            return None
        o = owning[0]
        p = roles[1] if roles[0] == o else roles[0]
        if not self.owners_carry_card(t.label, o, p):
            return None
        hint = p if p in self.defs or p != f"{o}_role" else o
        return _SlotRelation(t.label, self.unmangle(o, ("_attr",)), o, p, None, hint)

    def as_sub_slot_relation(self, t: TypeDef) -> Optional[_SlotRelation]:
        parent = self.slot_relations.get(t.sup)
        if parent is None or not self.is_link_relation(t):
            return None
        own = [r for r in t.relates if r.specializes == parent.owning_role]
        played = [r for r in t.relates if r.specializes == parent.played_role]
        if len(own) != 1 or len(played) > 1 or len(own) + len(played) != len(t.relates):
            return None
        o = own[0].role
        if t.label not in (o, f"{o}_rel"):
            return None
        p = played[0].role if played else parent.played_role
        if not self.owners_carry_card(t.label, o, p if played else None):
            return None
        hint = None
        if played:
            suffix = f"_{parent.played_role}"
            hint = p[: -len(suffix)] if p.endswith(suffix) and p[: -len(suffix)] else p
        return _SlotRelation(t.label, self.unmangle(o, ("_attr",)), o, p, t.sup, hint)

    def as_narrowing(self, t: TypeDef) -> Optional[_Narrowing]:
        base = self.slot_relations.get(t.sup)
        if base is None or len(t.relates) != 1 or not self.is_link_relation(t):
            return None
        r = t.relates[0]
        suffix = f"_{base.played_role}"
        if (
            r.specializes != base.played_role
            or not r.role.endswith(suffix)
            or not t.label.startswith(f"{base.relation}_")
        ):
            return None
        cls = t.label[len(base.relation) + 1 :]
        while cls not in self.defs and "_rel" in cls:
            cls = cls[: cls.rindex("_rel")]
        if cls not in self.defs or self.defs[cls].kind != "entity":
            return None
        return _Narrowing(t.label, t.sup, cls, r.role, r.role[: -len(suffix)])

    def resolve_range(self, hint: Optional[str], players: list[str], fallback_name: str) -> Optional[str]:
        """Return the class covering a role's players, making a mixin if none does."""
        if hint in self.classes and not self.classes[hint].mixin:
            tree = set(self.subtree(hint)) if hint in self.defs else {hint}
            outside = [p for p in players if p not in tree]
            if not outside:
                return hint
            name = self.unique_element_name(fallback_name)
            logger.warning(
                "Role named after %s is also played by %s; its range is widened to mixin %s",
                hint,
                ", ".join(outside),
                name,
            )
            players = [hint, *outside]
            hint = name
        elif hint is None:
            if len(players) == 1:
                return players[0]
            hint = fallback_name
        mixin = self.classes.get(hint)
        if mixin is None:
            mixin = ClassDefinition(hint, mixin=True)
            self.classes[hint] = mixin
        for player in players:
            cls = self.classes[player]
            if hint not in cls.mixins:
                cls.mixins.append(hint)
        return hint

    # ------------------------------------------------------------------ building

    def build(self) -> None:
        self.classify_relations()
        if self.round_trip is None:
            self.round_trip = bool(self.slot_relations)
        if not self.round_trip:
            self.slot_relations, self.narrowings = {}, {}
            self.relationship_classes = self.by_depth("relation")
        for label in self.defs:
            t = self.defs[label]
            if t.kind == "entity" or label in self.relationship_classes:
                self.classes[label] = self.new_class(t)
        for struct in self.tq.structs.values():
            self.classes[struct.name] = self.new_struct_class(struct)
        for t in self.tq.of_kind("attribute"):
            self.attr_slot_names[t.label] = self.unmangle(t.label, ("_attr",))
        for t in self.tq.of_kind("attribute"):
            self.add_attribute_slot(t)
        for label in self.slot_relations:
            self.add_slot_relation_slot(self.slot_relations[label])
        for label in self.defs:
            if label in self.classes:
                self.add_owns(self.defs[label])
        for label in self.relationship_classes:
            self.add_roles(self.defs[label])
        for narrowing in self.narrowings.values():
            self.add_narrowing(narrowing)
        self.assign_attribute_owners()
        self.assign_slot_relation_players()
        self.resolve_domains()
        self.hoist()
        self.guard_inherited_domains()
        if self.tq.functions:
            logger.warning(
                "TypeDB functions have no LinkML equivalent and were skipped: %s", ", ".join(self.tq.functions)
            )

    def new_class(self, t: TypeDef) -> ClassDefinition:
        c = ClassDefinition(t.label)
        if t.sup:
            c.is_a = t.sup
        if t.annotations.abstract:
            c.abstract = True
        if t.annotations.doc:
            c.description = t.annotations.doc
        if t.kind == "relation" and not t.sup:
            c.represents_relationship = True
        self.warn_unmapped(t.annotations, t.label)
        return c

    def new_struct_class(self, struct) -> ClassDefinition:
        c = ClassDefinition(struct.name)
        for f in struct.fields:
            slot = SlotDefinition(f.name, range=self.value_range(f.value_type))
            if not f.optional:
                slot.required = True
            c.attributes[f.name] = slot
        return c

    def value_range(self, value_type: Optional[str]) -> Optional[str]:
        if value_type is None:
            return None
        if value_type in self.tq.structs:
            return value_type
        if value_type == "duration" and "duration" not in self.types:
            self.types["duration"] = TypeDefinition(
                "duration",
                typeof="string",
                uri="xsd:duration",
                description="An ISO 8601 duration, stored in TypeDB as a duration value",
            )
        if value_type == "datetime-tz":
            logger.warning("datetime-tz has no LinkML type of its own; imported as datetime")
        return VALUE_TYPE_RANGES.get(value_type, "string")

    def warn_unmapped(self, ann: Annotations, where: str) -> None:
        for name in ann.other:
            logger.warning("@%s on %s has no LinkML equivalent and was skipped", name, where)

    def add_attribute_slot(self, t: TypeDef) -> None:
        name = self.attr_slot_names[t.label]
        slot = SlotDefinition(name)
        if t.sup and t.sup in self.attr_slot_names:
            slot.is_a = self.attr_slot_names[t.sup]
        elif t.value_type:
            slot.range = self.value_range(t.value_type)
            if t.value_type in self.tq.structs:
                slot.inlined = True
        if t.annotations.abstract:
            slot.abstract = True
        if t.annotations.doc:
            slot.description = t.annotations.doc
        va = t.value_annotations
        if va.regex is not None:
            slot.pattern = va.regex
        if va.range:
            slot.minimum_value = _bound(va.range[0], self.attribute_value_type(t.label))
            slot.maximum_value = _bound(va.range[1], self.attribute_value_type(t.label))
        if va.values is not None:
            enum = self.new_enum(name, va.values, t.label)
            if enum:
                slot.range = enum
        self.warn_unmapped(t.annotations, t.label)
        self.warn_unmapped(va, t.label)
        self.slots[name] = slot

    def inherited_value_range(self, slot_name: str) -> Optional[str]:
        """Return the range an attribute slot gets through ``is_a``, or None for a slot that is no attribute."""
        label = next((lb for lb, name in self.attr_slot_names.items() if name == slot_name), None)
        return self.value_range(self.attribute_value_type(label)) if label else None

    def attribute_value_type(self, label: str) -> Optional[str]:
        for t in [label, *self.ancestors(label)]:
            if self.defs[t].value_type:
                return self.defs[t].value_type
        return None

    def new_enum(self, base: str, values: list, where: str) -> Optional[str]:
        if not all(isinstance(v, str) for v in values):
            logger.warning("@values on %s lists non-string values, which a LinkML enum can't hold; skipped", where)
            return None
        name = self.unique_element_name(f"{camelcase(base)}Enum")
        self.enums[name] = EnumDefinition(name, permissible_values={v: PermissibleValue(v) for v in values})
        return name

    def add_slot_relation_slot(self, sr: _SlotRelation) -> None:
        # A LinkML slot can be scalar on one class and class-ranged on another, so it may already exist.
        slot = self.slots.setdefault(sr.slot, SlotDefinition(sr.slot))
        t = self.defs[sr.relation]
        if t.annotations.doc and not slot.description:
            slot.description = t.annotations.doc
        if sr.parent:
            slot.is_a = self.slot_relations[sr.parent].slot
        if sr.range_hint is not None:
            self.link_ranges[sr.relation] = self.resolve_range(
                sr.range_hint, self.players(sr.relation, sr.played_role), f"{sr.slot}_range"
            )

    def add_owns(self, t: TypeDef) -> None:
        cls = self.classes[t.label]
        inherited = set().union(*(self.owned(a) for a in self.ancestors(t.label))) if t.sup else set()
        family = set().union(*(self.owned(d) for d in self.subtree(t.label)))
        has_identifier = False
        for o in t.owns:
            if o.attribute not in self.attr_slot_names:
                raise ValueError(f"{t.label} owns {o.attribute!r}, which is not an attribute type")
            slot_name = self.attr_slot_names[o.attribute]
            ann = o.annotations
            where = f"{t.label} owns {o.attribute}"
            self.warn_unmapped(ann, where)
            props = self.constraint_props(ann, o.attribute)
            card = ann.card
            if self.round_trip and card and card[1] is None and self.has_owned_subattribute(o.attribute, family):
                card = (card[0], 1)  # gen-typedb opens the bound because TypeDB counts subtypes too
            props.update(card_to_slot_properties(card))
            if ann.values is not None:
                enum = self.new_enum(f"{t.label}_{slot_name}", ann.values, where)
                if enum:
                    self.usage(cls, slot_name)["range"] = enum
            if o.attribute in inherited:
                self.usage(cls, slot_name).update(props)
                continue
            if ann.key and not has_identifier:
                props["identifier"] = True
                has_identifier = True
            elif ann.key:
                props["required"] = True
                self.add_unique_key(cls, slot_name)
            if ann.unique:
                self.add_unique_key(cls, slot_name)
            self.attr_owns.append((t.label, o.attribute, props, ann.card))

    def assign_attribute_owners(self) -> None:
        """Decide which owned attributes are declared and which come from the slot's ``domain``."""
        by_attr: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for label, attr, props, _ in self.attr_owns:
            by_attr.setdefault(attr, []).append((label, props))
        descendants = {a: [d for d in by_attr if d != a and a in self.ancestors(d)] for a in by_attr}
        subtrees: dict[str, set[str]] = {}
        domain_mode: set[str] = set()
        for label, attr, _, card in self.attr_owns if self.round_trip else []:
            if (card and card[1] is None) or attr in domain_mode:
                continue
            tree = subtrees.setdefault(label, set(self.subtree(label)) | set(self.ancestors(label)))
            for d in descendants[attr]:
                if d in domain_mode or not any(owner in tree for owner, _ in by_attr[d]):
                    continue
                for candidate in sorted((d, attr), key=lambda a: len(by_attr[a])):
                    if all(p == by_attr[candidate][0][1] for _, p in by_attr[candidate]):
                        domain_mode.add(candidate)
                        break
                else:
                    logger.warning("Cannot tell whether %s or %s is domain-owned on %s", attr, d, label)
                if attr in domain_mode:
                    break
        for label, attr, props, _ in self.attr_owns:
            slot_name = self.attr_slot_names[attr]
            if attr in domain_mode:
                self.domain_players.setdefault(slot_name, []).append((label, props))
            else:
                self.classes[label].slots.append(slot_name)
                self.uses.setdefault(slot_name, []).append((label, props))

    def constraint_props(self, ann: Annotations, attribute: str) -> dict[str, Any]:
        props: dict[str, Any] = {}
        if ann.regex is not None:
            props["pattern"] = ann.regex
        if ann.range:
            value_type = self.attribute_value_type(attribute)
            props["minimum_value"] = _bound(ann.range[0], value_type)
            props["maximum_value"] = _bound(ann.range[1], value_type)
        return props

    def has_owned_subattribute(self, attribute: str, family: set[str]) -> bool:
        return any(a != attribute and attribute in self.ancestors(a) for a in family)

    def add_unique_key(self, cls: ClassDefinition, slot_name: str) -> None:
        key_name = f"{cls.name}_{slot_name}_key"
        cls.unique_keys[key_name] = UniqueKey(unique_key_name=key_name, unique_key_slots=[slot_name])

    def usage(self, cls: ClassDefinition, slot_name: str) -> dict[str, Any]:
        return self.usages.setdefault((cls.name, slot_name), {})

    def slot_relation_descendants(self, relation: str) -> set[str]:
        return {r for r in self.slot_relations if r != relation and relation in self.ancestors(r)}

    def assign_slot_relation_players(self) -> None:
        """Decide whether each class playing a slot's owning role declares the slot or is its ``domain``."""
        played: dict[str, dict] = {}
        declared: dict[str, set[str]] = {}
        for label in self.classes:
            if label not in self.defs:
                continue
            played[label] = {
                p.relation: p
                for p in self.defs[label].plays
                if p.relation in self.slot_relations and p.role == self.slot_relations[p.relation].owning_role
            }
            available = set(played[label])
            for a in self.ancestors(label):
                available.update(p.relation for p in self.defs[a].plays)
            # A relationship class turns a declared class-ranged slot into a role, so it only plays by domain.
            if label in self.relationship_classes:
                declared[label] = set()
            else:
                declared[label] = {r for r in played[label] if self.slot_relation_descendants(r) <= available}

        def implied(label: str, relation: str) -> bool:
            return any(a in declared[label] for a in self.ancestors(relation))

        changed = True
        while changed:
            changed = False
            for relation in self.slot_relations:
                players = [lb for lb in played if relation in played[lb] and not implied(lb, relation)]
                if any(relation not in declared[lb] for lb in players) and any(
                    relation in declared[lb] for lb in played
                ):
                    for lb in played:
                        declared[lb].discard(relation)
                    changed = True

        for label, relations in played.items():
            cls = self.classes[label]
            for relation, p in relations.items():
                sr = self.slot_relations[relation]
                props = card_to_slot_properties(p.annotations.card)
                if self.link_ranges.get(relation):
                    props["range"] = self.link_ranges[relation]
                if implied(label, relation):
                    self.implied_uses.setdefault(sr.slot, []).append(props)
                elif relation in declared[label]:
                    if sr.slot not in cls.slots:
                        cls.slots.append(sr.slot)
                    self.uses.setdefault(sr.slot, []).append((label, props))
                else:
                    self.domain_players.setdefault(sr.slot, []).append((label, props))

    def guard_inherited_domains(self) -> None:
        """Stop an unused slot from inheriting a domain through ``is_a``, which gen-typedb would honour."""
        for name, slot in self.slots.items():
            if name in self.uses or name in self.domain_players or slot.domain:
                continue
            seen, cur = set(), slot.is_a
            while cur and cur in self.slots and cur not in seen:
                seen.add(cur)
                if self.slots[cur].domain:
                    slot.abstract = True
                    break
                cur = self.slots[cur].is_a

    def add_roles(self, t: TypeDef) -> None:
        cls = self.classes[t.label]
        for r in t.relates:
            players = self.players(t.label, r.role)
            if r.specializes:
                parent_slot = self.role_slot_for(t.label, r.specializes)
                suffix = f"_{r.specializes}"
                if self.round_trip and parent_slot and r.role.endswith(suffix) and r.role[: -len(suffix)]:
                    hint = r.role[: -len(suffix)]
                    self.role_slot_names[(t.label, r.role)] = parent_slot
                    self.usage(cls, parent_slot)["range"] = self.resolve_range(
                        hint, players, f"{t.label}_{r.role}_player"
                    )
                    continue
            name = self.unmangle(r.role, ("_attr",))
            self.role_slot_names[(t.label, r.role)] = name
            slot = self.slots.setdefault(name, SlotDefinition(name))
            if r.specializes:
                parent_slot = self.role_slot_for(t.label, r.specializes)
                if parent_slot and parent_slot != name:
                    slot.is_a = parent_slot
            props = card_to_slot_properties(r.annotations.card)
            if players or not slot.is_a:
                props["range"] = self.resolve_range(None, players, f"{t.label}_{r.role}_player")
            self.warn_unmapped(r.annotations, f"{t.label} relates {r.role}")
            if name not in cls.slots:
                cls.slots.append(name)
            self.uses.setdefault(name, []).append((t.label, props))

    def role_slot_for(self, relation: str, role: str) -> Optional[str]:
        for label in self.ancestors(relation):
            if (label, role) in self.role_slot_names:
                return self.role_slot_names[(label, role)]
        return None

    def add_narrowing(self, n: _Narrowing) -> None:
        cls = self.classes[n.narrowing_class]
        slot_name = self.slot_relations[n.base].slot
        players = self.players(n.relation, n.role)
        self.usage(cls, slot_name)["range"] = self.resolve_range(n.range_hint, players, f"{cls.name}_{slot_name}_range")

    def slot_depth(self, slot_name: str) -> int:
        depth, cur, seen = 0, self.slots[slot_name].is_a, set()
        while cur in self.slots and cur not in seen:
            seen.add(cur)
            depth, cur = depth + 1, self.slots[cur].is_a
        return depth

    def inherited_value(self, slot_name: str, key: str) -> Any:
        """Return the value ``slot_name`` inherits for ``key`` through ``is_a``."""
        cur, seen = self.slots[slot_name].is_a, set()
        while cur in self.slots and cur not in seen:
            seen.add(cur)
            value = getattr(self.slots[cur], key, None)
            if value is not None:
                return value
            cur = self.slots[cur].is_a
        return None

    def descendants_accept(self, slot_name: str, key: str, value: Any) -> bool:
        """Return True if every slot below ``slot_name`` can inherit or override ``value`` for ``key``."""
        if key == "range":
            return True
        for name in self.slots:
            if name == slot_name or slot_name not in self.slot_ancestors(name):
                continue
            values = [props.get(key) for _, props in self.uses.get(name, [])]
            if key in BOOLEAN_KEYS:
                values = [v or None for v in values]
            if any(v != value for v in values) and not (values and _is_set(values[0]) and len(set(values)) == 1):
                return False
        return True

    def slot_ancestors(self, slot_name: str) -> list[str]:
        result, cur = [], self.slots[slot_name].is_a
        while cur in self.slots and cur not in result:
            result.append(cur)
            cur = self.slots[cur].is_a
        return result

    def resolve_domains(self) -> None:
        """Give each domain-played or domain-owned slot its domain, a mixin if several classes share it."""
        for slot_name, players in self.domain_players.items():
            if slot_name in self.uses:
                for label, props in players:
                    self.classes[label].slots.append(slot_name)
                    self.uses[slot_name].append((label, props))
                continue
            owners = [label for label, _ in players]
            self.slots[slot_name].domain = self.resolve_range(
                owners[0] if len(owners) == 1 else None, owners, f"{slot_name}_domain"
            )
            self.implied_uses.setdefault(slot_name, []).extend(props for _, props in players)

    def hoist(self) -> None:
        """Put each property every user of a slot agrees on onto the slot, the rest onto slot_usage."""
        # Parents first, since a slot inherits through is_a whatever its parent is given here.
        for slot_name in sorted(self.uses, key=self.slot_depth):
            uses = self.uses[slot_name]
            slot = self.slots[slot_name]
            for key, default in HOISTABLE.items():
                values = [props.get(key, default) for _, props in uses]
                if key in BOOLEAN_KEYS:
                    values = [bool(v) for v in values]
                current = getattr(slot, key, None)
                if key == "range" and current is None:
                    current = self.inherited_value_range(slot_name)
                    if current is None and len(set(values)) > 1:
                        # A class-ranged slot needs a class range of its own, or gen-typedb makes it a string attribute.
                        current = slot.range = Counter(v for v in values if _is_set(v)).most_common(1)[0][0]
                if _is_set(current):
                    targets = [(c, v) for (c, _), v in zip(uses, values, strict=True) if _is_set(v) and v != current]
                else:
                    inherited = self.inherited_value(slot_name, key)
                    if key in BOOLEAN_KEYS:
                        inherited = bool(inherited)
                    unanimous = all(v == values[0] for v in values)
                    if unanimous and values[0] == inherited:
                        continue
                    if unanimous and self.descendants_accept(slot_name, key, values[0]):
                        setattr(slot, key, values[0])
                        continue
                    targets = [(c, v) for (c, _), v in zip(uses, values, strict=True) if v != inherited and _is_set(v)]
                for cls_name, value in targets:
                    self.usages.setdefault((cls_name, slot_name), {}).setdefault(key, value)
        for sr in self.slot_relations.values():
            slot = self.slots[sr.slot]
            if sr.slot not in self.uses and slot.range is None and self.link_ranges.get(sr.relation):
                slot.range = self.link_ranges[sr.relation]
        for slot_name, implied in self.implied_uses.items():
            if slot_name in self.uses or not implied:
                continue
            if all(p == implied[0] for p in implied):
                for key, value in implied[0].items():
                    setattr(self.slots[slot_name], key, value)
        for (cls_name, slot_name), props in self.usages.items():
            if not props:
                continue
            cls = self.classes[cls_name]
            usage = cls.slot_usage.get(slot_name) or SlotDefinition(slot_name)
            for key, value in props.items():
                setattr(usage, key, value)
            cls.slot_usage[slot_name] = usage


@dataclass
class TypeDBImportEngine(ImportEngine):
    """Maps a TypeDB 3.x schema to a LinkML schema.

    :ivar round_trip: undo ``gen-typedb`` conventions; ``None`` detects them
    :ivar container_class: name of a ``tree_root`` class to add, one slot per concrete class
    """

    round_trip: Optional[bool] = None
    container_class: Optional[str] = None

    def convert(
        self,
        file: str,
        name: Optional[str] = None,
        model_uri: Optional[str] = None,
        identifier: Optional[str] = None,
        **kwargs,
    ) -> SchemaDefinition:
        """Convert a ``.tql`` file of ``define`` queries."""
        path = Path(file)
        return self.convert_text(path.read_text(), name=name or path.stem, model_uri=model_uri)

    def convert_database(
        self,
        database: str,
        address: str = "127.0.0.1:1729",
        username: str = "admin",
        password: str = "password",
        tls: Optional[bool] = None,
        name: Optional[str] = None,
        model_uri: Optional[str] = None,
        **kwargs,
    ) -> SchemaDefinition:
        """Convert a live database's schema; an ``https://`` address turns TLS on."""
        return self.convert_text(
            fetch_database_schema(database, address, username, password, tls),
            name=name or database,
            model_uri=model_uri,
        )

    def convert_text(self, text: str, name: str = "typedb_schema", model_uri: Optional[str] = None) -> SchemaDefinition:
        """Convert TypeQL ``define`` text to a LinkML schema."""
        return self.convert_typeql_schema(parse_typeql_schema(text), name=name, model_uri=model_uri)

    def convert_typeql_schema(
        self, tq: TypeQLSchema, name: str = "typedb_schema", model_uri: Optional[str] = None
    ) -> SchemaDefinition:
        schema_name = underscore(name.replace("-", "_"))
        sb = SchemaBuilder(schema_name, id=model_uri or f"https://w3id.org/{schema_name}")
        sb.add_defaults()
        schema = sb.schema
        mapper = _Mapper(tq, round_trip=self.round_trip)
        mapper.build()
        if mapper.types:
            sb.add_prefix("xsd", "http://www.w3.org/2001/XMLSchema#")
        schema.types = mapper.types
        schema.enums = mapper.enums
        schema.slots = mapper.slots
        if self.container_class:
            mapper.classes[self.container_class] = self.container(mapper.classes)
        schema.classes = mapper.classes
        return schema

    def container(self, classes: dict[str, ClassDefinition]) -> ClassDefinition:
        """Return a ``tree_root`` class with one multivalued slot per concrete class."""
        container = ClassDefinition(self.container_class, tree_root=True)
        for cls in classes.values():
            if cls.abstract or cls.mixin or cls.name == self.container_class:
                continue
            container.attributes[cls.name] = SlotDefinition(
                cls.name, range=cls.name, multivalued=True, inlined_as_list=True
            )
        return container


def fetch_database_schema(
    database: str,
    address: str = "127.0.0.1:1729",
    username: str = "admin",
    password: str = "password",
    tls: Optional[bool] = None,
) -> str:
    """Return the TypeQL ``define`` text of a live database's schema."""
    try:
        from typedb.driver import Credentials, DriverOptions, DriverTlsConfig, TypeDB
    except ImportError as e:
        raise ImportError(
            "Reading a live TypeDB database needs the TypeDB driver: pip install 'schema-automator[typedb]'"
        ) from e
    for scheme, scheme_tls in (("https://", True), ("http://", False)):
        if address.startswith(scheme):
            address = address[len(scheme) :]
            tls = scheme_tls if tls is None else tls
    tls_config = DriverTlsConfig.enabled_with_native_root_ca() if tls else DriverTlsConfig.disabled()
    driver = TypeDB.driver(address, Credentials(username, password), DriverOptions(tls_config))
    try:
        return driver.databases.get(database).schema()
    finally:
        driver.close()
