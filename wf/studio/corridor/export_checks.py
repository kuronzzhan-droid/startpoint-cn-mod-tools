"""Locale and certificate checks shared by the corridor export projection."""

from . import jsonio, locales_projection
from .encounters import theme_encounters

CERTIFICATE_ROLES = {"sr005", "themes", "legacy_encounters", "effects_v6", "difficulty_v6",
                     "difficulty_v7", "scaling", "r9"}
BATTLE_ROLES = CERTIFICATE_ROLES | {"rules", "relics_v6", "legacy_relics"}
_MISSING = object()


def check(code, pointer, **details):
    return {"code": code, "pointer": pointer, **details}


def _tables(locales):
    return {lang: locales.get(lang, {}) for lang in ("zh", "en")}


def client_locales(base, draft, *, bindings, changed_roles):
    """Check each story layer and project the client table once."""
    issues = []
    for role in ("stories", "story_extension"):
        if role in changed_roles:
            story = locales_projection.project({}, stories=draft[role])
            issues.extend(_locale_issues(story, role))
    if "locales" not in changed_roles:
        return None, issues

    before, after = _tables(base.get("locales", {})), _tables(draft["locales"])
    text = locales_projection.project(after, client_bindings=bindings)
    issues.extend(_locale_issues(text, "locales"))
    changed_keys = {key for lang in ("zh", "en") for key in before[lang].keys() | after[lang].keys()
                    if before[lang].get(key) != after[lang].get(key)}
    # Include removed keys when checking how the compiler table is addressed.
    prior = locales_projection.project(before, client_bindings=bindings)
    unmapped = (set(text.unmapped) | set(prior.unmapped)) & changed_keys
    issues.extend(check("LOCALE_BINDING_MISSING", "/data/effective_inputs/locales", key=key)
                  for key in sorted(unmapped))
    return text.client, issues


def _locale_issues(projection, role):
    return [check("LOCALE_" + issue.code.upper(), f"/data/effective_inputs/{role}",
                  key=issue.key, sources=list(issue.sources)) for issue in projection.issues]


def patch_legacy_locales(draft, workspace, baseline):
    """Carry locale commands from the legacy tab through the locked text layer."""
    if not baseline:
        return []
    old, new = (_tables(item["data"].get("locales", {})) for item in (baseline, workspace))
    if old == new:
        return []
    if "locales" not in draft:
        return [check("LOCALE_SOURCE_MISSING", "/data/effective_inputs/locales")]
    issues = []
    for lang in ("zh", "en"):
        current = draft["locales"].setdefault(lang, {})
        for key in sorted(old[lang].keys() | new[lang].keys()):
            before, after = old[lang].get(key, _MISSING), new[lang].get(key, _MISSING)
            actual = current.get(key, _MISSING)
            if before == after or actual == after:
                continue
            if actual != before:
                issues.append(check("LOCALE_PREIMAGE_MISMATCH", f"/data/effective_inputs/locales/{lang}", key=key))
            if after is _MISSING:
                current.pop(key, None)
            else:
                current[key] = after
    return issues


def check_legacy_inputs(workspace, baseline):
    data = workspace["data"]
    effective = data.get("effective_inputs", {})
    sr005 = data.get("sr005")
    if sr005 and (sr005.get("themes") != effective.get("themes") or sr005.get("catalog") != effective.get("sr005")):
        yield check("LEGACY_ENCOUNTER_NOT_PROJECTED", "/data/sr005")
    if not baseline:
        return
    roles = {"rules": "rules", "relics": "legacy_relics", "events": "legacy_events",
             "pool_overlay": "pool_overlay", "encounter_pool": "legacy_encounters"}
    before = baseline["data"]
    base_inputs = before.get("effective_inputs", {})
    for key, role in roles.items():
        if before.get(key) != data.get(key) and base_inputs.get(role) == effective.get(role):
            yield check("LEGACY_INPUT_NOT_PROJECTED", f"/data/{key}", role=role)
    if before.get("tier_overrides") != data.get("tier_overrides"):
        yield check("LEGACY_INPUT_NOT_PROJECTED", "/data/tier_overrides", role="tier_overrides")


def _hosts(snapshot):
    if not {"themes", "sr005"} <= snapshot.keys():
        return {}
    matrix = theme_encounters({"themes": snapshot["themes"], "catalog": snapshot["sr005"]})
    return {
        theme["theme_id"]: [
            {key: row[key] for key in ("quest_id", "source_quest_id", "native_manifest_hash")}
            for rows in theme["hosts"].values() for row in rows
        ] for theme in matrix["themes"]
    }


def certificate_impact(before, after, roles, certificate_key, locked):
    affected = roles & CERTIFICATE_ROLES
    for role, exempt in (("relics_v6", {"economy"}), ("rules", {"shop"}), ("legacy_relics", set())):
        if role in roles:
            old, new = before[role], after[role]
            if isinstance(old, dict) and isinstance(new, dict):
                old, new = ({key: value for key, value in row.items() if key not in exempt} for row in (old, new))
            if old != new:
                affected.add(role)
    if not affected:
        return {"status": "unaffected", "hosts": [], "roles": []}
    old_hosts, new_hosts = _hosts(before), _hosts(after)
    all_themes = old_hosts.keys() | new_hosts.keys()
    if affected == {"themes"}:
        old = {t["theme_id"]: t for t in before.get("themes", {}).get("themes", [])}
        new = {t["theme_id"]: t for t in after.get("themes", {}).get("themes", [])}
        all_themes = {key for key in all_themes if old.get(key) != new.get(key)}
    hosts = {}
    for theme in all_themes:
        for row in old_hosts.get(theme, []) + new_hosts.get(theme, []):
            if row["quest_id"] is not None:
                hosts[jsonio.canonical(row)] = row
    # The authoritative certificate and its new admission evidence are owned by the release line.
    return {"status": "pending_certification", "roles": sorted(affected),
            "hosts": [hosts[key] for key in sorted(hosts)],
            "base": {"logicalPath": certificate_key, "sha256": locked.get(certificate_key)}}


def changed_fields(before, after):
    from .diff import pointer_diff

    # Sort object members for reproducible pointer ordering. Arrays retain runtime order.
    style = jsonio.Style(sort_keys=True)
    ordered = [jsonio.parse(jsonio.dumps(doc, style)) for doc in (before, after)]
    rows = pointer_diff(*ordered, limit=2001)
    return {"changes": rows[:2000], "truncated": len(rows) > 2000}
