"""DB-VN-RENAME-001 — rename tp_ tables to Vietnamese names, keeping data, ids, keys and Odoo metadata.

One implementation shared by:
- ``tp_core/migrations/20.0.1.1.0/pre-migrate.py`` (runs before any table-owning module initialises);
- ``tp_digital_office/migrations/20.0.2.4.2/pre-migrate.py`` (legacy relation drop);
- ``scripts/db_vn_rename/db_vn_rename_cli.py`` (preflight / dry-run / apply / postcheck).

Works with an Odoo cursor or a plain psycopg2 cursor, on PostgreSQL 16 and 18. Every step is
idempotent: a table already renamed is only re-checked; metadata updates match the old names only.
Never drops a table that holds rows, never uses CASCADE, never disables constraints.
"""
import json
import os
import re
import zlib

MAP_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "db_vn_rename_map.json")
_SAFE = re.compile(r"^[a-z0-9_]+$")


class RenameError(Exception):
    pass


def load_map(path=MAP_PATH):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def make_identifier(identifier):
    """Same algorithm as odoo.tools.sql.make_identifier (63-char limit, crc32 suffix)."""
    if len(identifier) > 63:
        return f"{identifier[:54]}_{zlib.crc32(identifier.encode()):08x}"
    return identifier


def _q(name):
    return '"' + name.replace('"', '""') + '"'


def _table_exists(cr, name):
    cr.execute("""SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname = current_schema() AND c.relname = %s AND c.relkind IN ('r', 'p')""", [name])
    return bool(cr.fetchone())


def _relation_name_exists(cr, name):
    cr.execute("""SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname = current_schema() AND c.relname = %s""", [name])
    return bool(cr.fetchone())


def _count(cr, name):
    cr.execute(f"SELECT count(*) FROM {_q(name)}")  # noqa: S608 - name comes from pg_class / the map
    return cr.fetchone()[0]


def _version_tuple(v):
    return tuple(int(p) for p in re.findall(r"\d+", v or ""))


# --------------------------------------------------------------------------------------------- plan
def table_states(cr, mapping):
    rows = []
    for t in mapping["tables"]:
        old_e, new_e = _table_exists(cr, t["old"]), _table_exists(cr, t["new"])
        state = ("rename" if old_e and not new_e else "done" if new_e and not old_e
                 else "conflict" if old_e and new_e else "not_applicable")
        row = dict(t, state=state)
        if old_e:
            row["old_rows"] = _count(cr, t["old"])
        if new_e:
            row["new_rows"] = _count(cr, t["new"])
        rows.append(row)
    return rows


def baseline_issues(cr, mapping):
    """Modules installed below the baseline would replay older migrations written for old table names."""
    cr.execute("SELECT name, latest_version, state FROM ir_module_module WHERE name LIKE 'tp\\_%%'")
    issues = []
    for name, version, state in cr.fetchall():
        base = mapping["baseline_versions"].get(name)
        if not base or state not in ("installed", "to upgrade", "to remove"):
            continue
        if _version_tuple(version) < _version_tuple(base):
            issues.append(f"{name} installed {version} < baseline {base}")
    return issues


def preflight(cr, mapping):
    states = table_states(cr, mapping)
    legacy = []
    for item in mapping.get("legacy_drop", []):
        legacy.append(dict(item, **_legacy_status(cr, item["name"])))
    return {
        "map": f'{mapping["id"]} v{mapping["map_version"]}',
        "baseline_issues": baseline_issues(cr, mapping),
        "counts": {s: sum(1 for r in states if r["state"] == s) for s in ("rename", "done", "conflict", "not_applicable")},
        "conflicts": [r for r in states if r["state"] == "conflict"],
        "tables": states,
        "legacy_drop": legacy,
        "foreign_sql": foreign_sql_references(cr, mapping),
    }


def foreign_sql_references(cr, mapping):
    """SQL views/functions/triggers or stored server-action code mentioning an old table name."""
    olds = [t["old"] for t in mapping["tables"]]
    found = []
    cr.execute("""SELECT c.relname, pg_get_viewdef(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname = current_schema() AND c.relkind IN ('v', 'm')""")
    for name, body in cr.fetchall():
        for o in olds:
            if re.search(rf"\b{o}\b", body or ""):
                found.append(f"view {name} -> {o}")
    cr.execute("""SELECT p.proname, p.prosrc FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                  WHERE n.nspname = current_schema()""")
    for name, body in cr.fetchall():
        for o in olds:
            if re.search(rf"\b{o}\b", body or ""):
                found.append(f"function {name} -> {o}")
    cr.execute("SELECT to_regclass('ir_act_server') IS NOT NULL")
    if cr.fetchone()[0]:
        cr.execute("SELECT id, code FROM ir_act_server WHERE code IS NOT NULL AND code ~ 'tp_'")
        for sid, code in cr.fetchall():
            for o in olds:
                if re.search(rf"\b{o}\b(?![.\w])", code or ""):  # "tp_contract.action_x" is an XML id
                    found.append(f"ir_act_server {sid} -> {o}")
    return found


# ------------------------------------------------------------------------------------- object names
def _table_columns(cr, table):
    cr.execute("""SELECT attnum, attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0
                  AND NOT attisdropped""", [table])
    return dict(cr.fetchall())


def _objects(cr, table):
    """Constraints, stand-alone indexes and owned sequences of ``table``: (kind, name, columns)."""
    cols = _table_columns(cr, table)
    out = []
    cr.execute("""SELECT conname, contype, conkey FROM pg_constraint WHERE conrelid = %s::regclass
                  ORDER BY conname""", [table])
    for name, contype, conkey in cr.fetchall():
        out.append(("con:" + contype, name, [cols.get(k, str(k)) for k in (conkey or [])]))
    cr.execute("""SELECT i.relname, x.indkey::int2[] FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid
                  WHERE x.indrelid = %s::regclass
                  AND NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid = x.indexrelid
                                  AND k.conrelid = x.indrelid)
                  ORDER BY i.relname""", [table])
    for name, indkey in cr.fetchall():
        out.append(("index", name, [cols.get(k, "expr") for k in (indkey or [])]))
    cr.execute("""SELECT s.relname, a.attname FROM pg_depend d
                  JOIN pg_class s ON s.oid = d.objid AND s.relkind = 'S'
                  LEFT JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid
                  WHERE d.refobjid = %s::regclass AND d.deptype IN ('a', 'i') ORDER BY s.relname""", [table])
    for name, col in cr.fetchall():
        out.append(("sequence", name, [col] if col else []))
    return out, list(cols.values())


def _derived_name(new, kind, columns):
    joined = "_".join(columns) if columns else ""
    suffix = {
        "con:p": "pkey", "con:f": "fkey", "con:u": "key", "con:c": "check", "con:x": "excl", "con:n": "not_null",
        "index": "idx", "sequence": "seq",
    }.get(kind, "obj")
    if kind == "con:p":
        return make_identifier(f"{new}_pkey")
    return make_identifier(f"{new}_{joined}_{suffix}" if joined else f"{new}_{suffix}")


def new_object_name(old, new, kind, name, columns, table_columns):
    """Name an object of a renamed table the way Odoo/PostgreSQL would have named it on ``new``."""
    if name.startswith(old + "_") and len(name) < 63:
        return make_identifier(new + name[len(old):])
    if len(name) == 63 and name.startswith(old + "__"):
        # Odoo field index truncated with a crc suffix: recover the column
        for col in table_columns:
            if make_identifier(f"{old}__{col}_index") == name:
                return make_identifier(f"{new}__{col}_index")
    return _derived_name(new, kind, columns)


# ------------------------------------------------------------------------------------------ apply
def _rename_objects(cr, old, new, log, dry_run):
    """Rename constraints/indexes/sequences of table ``new`` still named after ``old``."""
    objs, table_columns = _objects(cr, new)
    planned, renames = set(), []
    taken = {name for _k, name, _c in objs}
    for kind, name, columns in objs:
        if name.startswith(new + "_"):
            continue  # already in the new scheme
        target = new_object_name(old, new, kind, name, columns, table_columns)
        base, n = target, 2
        while target in planned or (target in taken and target != name) or (
                target != name and kind in ("index", "sequence", "con:p", "con:u", "con:x")
                and _relation_name_exists(cr, target)):
            target = make_identifier(f"{base}_{n}")
            n += 1
        planned.add(target)
        if target != name:
            renames.append((kind, name, target))
    for kind, name, target in renames:
        if kind.startswith("con:"):
            sql = f"ALTER TABLE {_q(new)} RENAME CONSTRAINT {_q(name)} TO {_q(target)}"
        elif kind == "index":
            sql = f"ALTER INDEX {_q(name)} RENAME TO {_q(target)}"
        else:
            sql = f"ALTER SEQUENCE {_q(name)} RENAME TO {_q(target)}"
        log(f"  {sql}")
        if not dry_run:
            cr.execute(sql)
            cr.execute("UPDATE ir_model_constraint SET name = %s WHERE name = %s", [target, name])
    return renames


def _update_metadata(cr, old, new, log, dry_run):
    stmts = [
        ("UPDATE ir_model_fields SET relation_table = %s WHERE relation_table = %s", [new, old]),
        ("UPDATE ir_model_relation SET name = %s WHERE name = %s", [new, old]),
    ]
    changed = 0
    for sql, params in stmts:
        if dry_run:
            cr.execute(sql.replace("UPDATE ir_model_fields SET relation_table = %s WHERE", "SELECT count(*) FROM ir_model_fields WHERE")
                       .replace("UPDATE ir_model_relation SET name = %s WHERE", "SELECT count(*) FROM ir_model_relation WHERE"),
                       params[1:])
            changed += cr.fetchone()[0]
        else:
            cr.execute(sql, params)
            changed += cr.rowcount
    if changed:
        log(f"  metadata {old} -> {new}: {changed} row(s)")
    return changed


def apply(cr, mapping, log=print, dry_run=False, lock_timeout="15s", check_baseline=True, allow_drop_empty_new=False):
    """Rename every mapped table present under its old name. Raises RenameError before any DDL on conflicts."""
    if check_baseline:
        issues = baseline_issues(cr, mapping)
        if issues:
            raise RenameError("DB-VN-RENAME-001 baseline not met (upgrade to the baseline release first): "
                              + "; ".join(issues))
    states = table_states(cr, mapping)
    conflicts = [r for r in states if r["state"] == "conflict"]
    blocking = [r for r in conflicts if not (allow_drop_empty_new and r.get("new_rows") == 0)]
    if blocking:
        raise RenameError("DB-VN-RENAME-001 conflict, both old and new tables exist: "
                          + ", ".join(f'{r["old"]}({r.get("old_rows")})/{r["new"]}({r.get("new_rows")})' for r in blocking))
    if lock_timeout and not dry_run:
        cr.execute(f"SET LOCAL lock_timeout = '{lock_timeout}'")
    summary = {"renamed": [], "already": [], "not_applicable": [], "objects": 0, "metadata": 0, "dropped_empty_new": []}
    for r in states:
        old, new = r["old"], r["new"]
        if r["state"] == "not_applicable":
            summary["not_applicable"].append(old)
            continue
        if r["state"] == "conflict":  # only reachable with allow_drop_empty_new and an empty new table
            cr.execute("SELECT count(*) FROM pg_constraint WHERE confrelid = %s::regclass", [new])
            if cr.fetchone()[0]:
                raise RenameError(f"empty table {new} is referenced by foreign keys; resolve manually")
            log(f"DROP empty duplicate {new} (old {old} keeps {r.get('old_rows')} rows)")
            if not dry_run:
                cr.execute(f"DROP TABLE {_q(new)}")
            summary["dropped_empty_new"].append(new)
            r["state"] = "rename"
        if r["state"] == "rename":
            sql = f"ALTER TABLE {_q(old)} RENAME TO {_q(new)}"
            log(f"{sql}  -- {r.get('old_rows')} row(s), {r['kind']}, {r['module']}")
            if not dry_run:
                cr.execute(sql)
            summary["renamed"].append(old)
            target = old if dry_run else new
        else:
            summary["already"].append(old)
            target = new
        if dry_run and r["state"] == "rename":
            objs, table_columns = _objects(cr, old)
            for kind, name, columns in objs:
                if not name.startswith(new + "_"):
                    log(f"  would rename {name} -> {new_object_name(old, new, kind, name, columns, table_columns)}")
                    summary["objects"] += 1
        else:
            summary["objects"] += len(_rename_objects(cr, old, target, log, dry_run))
        summary["metadata"] += _update_metadata(cr, old, new, log, dry_run)
    return summary


# ---------------------------------------------------------------------------------- legacy drop
def _legacy_status(cr, name):
    if not _table_exists(cr, name):
        return {"exists": False}
    status = {"exists": True, "rows": _count(cr, name)}
    cr.execute("SELECT count(*) FROM ir_model_fields WHERE relation_table = %s", [name])
    status["fields"] = cr.fetchone()[0]
    cr.execute("SELECT count(*) FROM pg_constraint WHERE confrelid = %s::regclass", [name])
    status["fk_in"] = cr.fetchone()[0]
    cr.execute("""SELECT count(*) FROM pg_depend d JOIN pg_rewrite rw ON rw.oid = d.objid
                  WHERE d.refobjid = %s::regclass AND rw.ev_class <> %s::regclass""", [name, name])
    status["views"] = cr.fetchone()[0]
    status["droppable"] = status["rows"] == 0 and not status["fields"] and not status["fk_in"] and not status["views"]
    return status


def drop_legacy(cr, mapping, module=None, log=print, dry_run=False):
    result = {"dropped": [], "kept": [], "absent": []}
    for item in mapping.get("legacy_drop", []):
        if module and item["module"] != module:
            continue
        name = item["name"]
        st = _legacy_status(cr, name)
        if not st["exists"]:
            result["absent"].append(name)
            continue
        if not st["droppable"]:
            log(f"KEEP legacy {name}: {st}")
            result["kept"].append(name)
            continue
        log(f"DROP TABLE {name} (0 rows, no field/FK/view reference)")
        if not dry_run:
            cr.execute(f"DROP TABLE {_q(name)}")
            cr.execute("DELETE FROM ir_model_relation WHERE name = %s", [name])
            cr.execute("DELETE FROM ir_model_constraint WHERE name LIKE %s AND type IN ('f', 'u')",
                       [name.replace("_", "\\_") + "\\_%"])
        result["dropped"].append(name)
    return result


# ------------------------------------------------------------------------------------- postcheck
def postcheck(cr, mapping):
    problems = []
    for t in mapping["tables"]:
        old, new = t["old"], t["new"]
        if _table_exists(cr, old):
            problems.append(f"old table still present: {old}")
        if _table_exists(cr, new):
            objs, _cols = _objects(cr, new)
            for _kind, name, _c in objs:
                if not name.startswith(new + "_") and not (len(name) == 63 and name.startswith(new[:20])):
                    problems.append(f"{new}: object not named after the new table: {name}")
    olds = [t["old"] for t in mapping["tables"]]
    cr.execute("SELECT relation_table FROM ir_model_fields WHERE relation_table = ANY(%s)", [olds])
    problems += [f"ir_model_fields.relation_table still {r[0]}" for r in cr.fetchall()]
    cr.execute("SELECT name FROM ir_model_relation WHERE name = ANY(%s)", [olds])
    problems += [f"ir_model_relation still {r[0]}" for r in cr.fetchall()]
    for item in mapping.get("legacy_drop", []):
        st = _legacy_status(cr, item["name"])
        if st.get("exists") and st.get("droppable"):
            problems.append(f"legacy droppable table still present: {item['name']}")
    # duplicate constraints/indexes with identical definitions (would mean Odoo re-created an object)
    news = [t["new"] for t in mapping["tables"]]
    cr.execute("""SELECT c.relname, pg_get_indexdef(x.indexrelid) AS def FROM pg_index x
                  JOIN pg_class c ON c.oid = x.indrelid WHERE c.relname = ANY(%s)""", [news])
    seen = {}
    for rel, idef in cr.fetchall():
        key = (rel, re.sub(r"INDEX \S+ ON", "INDEX ON", idef))
        seen[key] = seen.get(key, 0) + 1
    problems += [f"duplicate index definition on {k[0]}: {k[1]}" for k, v in seen.items() if v > 1]
    return problems


def ensure_names_safe(mapping):
    for t in mapping["tables"]:
        for key in ("old", "new"):
            if not _SAFE.match(t[key]):
                raise RenameError(f"unsafe table name in map: {t[key]}")
