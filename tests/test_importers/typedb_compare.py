"""Compare TypeQL schemas by meaning rather than text, for the TypeDB importer's round-trip tests."""

from schema_automator.importers.typedb.typeql_schema import Annotations, TypeQLSchema, parse_typeql_schema

OWNS_DEFAULT_CARD = (0, 1)
RELATES_DEFAULT_CARD = (0, 1)
PLAYS_DEFAULT_CARD = (0, None)


def _ann(ann: Annotations, default_card=None) -> tuple:
    card = None if ann.card == default_card else ann.card
    values = tuple(ann.values) if ann.values is not None else None
    return card, ann.key, ann.unique, ann.regex, ann.range, values, ann.doc, tuple(sorted(ann.other))


def normalize(tq: TypeQLSchema) -> dict:
    """Return a comparable form of a schema: order, layout and default cardinalities are dropped."""
    result = {}
    for t in tq.types.values():
        result[t.label] = {
            "kind": t.kind,
            "sub": t.sup,
            "type": _ann(t.annotations),
            "value": (t.value_type, _ann(t.value_annotations)),
            "owns": {o.attribute: (_ann(o.annotations, OWNS_DEFAULT_CARD), o.ordered) for o in t.owns},
            "plays": {f"{p.relation}:{p.role}": _ann(p.annotations, PLAYS_DEFAULT_CARD) for p in t.plays},
            "relates": {
                r.role: (r.specializes, _ann(r.annotations, RELATES_DEFAULT_CARD), r.ordered) for r in t.relates
            },
        }
    return result


def schema_differences(expected: str, actual: str) -> list[str]:
    """Return a readable line per difference between two TypeQL schemas, or an empty list."""
    a, b = normalize(parse_typeql_schema(expected)), normalize(parse_typeql_schema(actual))
    diffs = [f"missing type {label}" for label in a.keys() - b.keys()]
    diffs += [f"extra type {label}" for label in b.keys() - a.keys()]
    for label in sorted(a.keys() & b.keys()):
        for part, want in a[label].items():
            got = b[label][part]
            if want == got:
                continue
            if isinstance(want, dict):
                for k in sorted(want.keys() | got.keys()):
                    if want.get(k) != got.get(k):
                        diffs.append(f"{label} {part} {k}: expected {want.get(k)}, got {got.get(k)}")
            else:
                diffs.append(f"{label} {part}: expected {want}, got {got}")
    return sorted(diffs)
