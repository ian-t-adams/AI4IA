"""Conservative lexical Bicep ownership checks; compilation remains a separate gate."""
from __future__ import annotations

import re
import hashlib
import posixpath
from collections import Counter

TOKEN = re.compile(
    r"(?P<comment>//[^\n]*|/\*[\s\S]*?\*/)"
    r"|(?P<string>'''[\s\S]*?'''|'(?:\\.|[^'\\])*')"
    r"|(?P<word>[A-Za-z_][A-Za-z_0-9]*)|(?P<other>[^\s])"
)


def tokens(source: str) -> list[tuple[str, str, int]]:
    return [
        (match.lastgroup or "", match.group(), match.start())
        for match in TOKEN.finditer(source)
        if match.lastgroup != "comment"
    ]


def declarations(source: str) -> tuple[list[dict], dict[str, set[str]]]:
    parts = tokens(source)
    rows = []
    bindings: dict[str, set[str]] = {}
    starts = [i for i, part in enumerate(parts) if part[1] in ("resource", "var", "param", "module", "output")]
    for index, start in enumerate(starts):
        kind = parts[start][1]
        if start + 2 >= len(parts) or parts[start + 1][0] != "word":
            continue
        name = parts[start + 1][1]
        end = starts[index + 1] if index + 1 < len(starts) else len(parts)
        definition = parts[start + 2:end]
        bindings[name] = {value for token_kind, value, _ in definition if token_kind == "word"}
        if kind != "resource" or parts[start + 2][0] != "string":
            continue
        resource_type = parts[start + 2][1][1:-1].split("@")[0]
        existing = parts[start + 3][1] == "existing"
        scope = None
        name_expression = None
        depth = 0
        for position, part in enumerate(definition[:-2]):
            if part[1] == "{":
                depth += 1
            elif part[1] == "}":
                depth -= 1
            if depth != 1:
                continue
            if part[1] == "name" and definition[position + 1][1] == ":" and name_expression is None:
                offset = definition[position + 2][2]
                line_end = source.find("\n", offset)
                name_expression = source[offset:line_end if line_end >= 0 else len(source)].strip()
            if part[1] in ("scope", "parent") and definition[position + 1][1] == ":" and scope is None:
                scope = definition[position + 2][1]
        rows.append({
            "symbol": name,
            "type": resource_type,
            "line": source.count("\n", 0, parts[start][2]) + 1,
            "existing": existing,
            "scope": scope,
            "nameExpression": name_expression,
            "_definition": " ".join(value for _, value, _ in definition),
        })
    return rows, bindings


def inspect(sources: dict[str, str], policy: dict) -> tuple[list[dict], list[str]]:
    inventory = []
    errors = []
    gateway_types = tuple(value.casefold() for value in policy["gatewayTypePrefixes"])
    app_types = tuple(value.casefold() for value in policy["appTypePrefixes"])
    gateway_files = set(policy["gatewayReferenceFiles"])
    gateway_symbols = {tuple(value) for value in policy["gatewaySupportingSymbols"]}
    app_references = {tuple(value) for value in policy.get("appReferenceSymbols", [])}
    app_children = {(row["file"], row["symbol"]): row for row in policy.get("appOwnedChildren", [])}
    child_writers: dict[str, str] = {}
    for path, source in sorted(sources.items()):
        parts = tokens(source)
        for index, part in enumerate(parts[:-2]):
            if part[1] == "module" and parts[index + 2][0] == "string":
                target = parts[index + 2][1][1:-1]
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
                if not target.endswith(".bicep") or resolved not in sources:
                    errors.append(f"{path}: uninspected module source: {target}")
        rows, bindings = declarations(source)
        counts = Counter(row["symbol"] for row in rows)
        for name, count in counts.items():
            if count > 1:
                errors.append(f"{path}: duplicate resource symbol/writer: {name}")
        allowed_children = set()
        for row in rows:
            expected = app_children.get((path, row["symbol"]))
            if expected:
                if any(row[key] != expected[key] for key in ("type", "scope", "nameExpression")):
                    errors.append(f"{path}:{row['line']}: app child identity/parent binding changed: {row['symbol']}")
                else:
                    allowed_children.add(row["symbol"])
                    if not row["existing"]:
                        if expected["writeAllowed"] is not True:
                            errors.append(f"{path}:{row['line']}: app child is reference-only: {row['symbol']}")
                        key = expected["writerKey"]
                        if key in child_writers:
                            errors.append(f"{path}:{row['line']}: duplicate app child writer: {key}")
                        child_writers[key] = path
        owners = {
            row["symbol"]: (
                "app" if (path, row["symbol"]) in app_references or row["symbol"] in allowed_children else
                "gateway" if row["type"].casefold().startswith(gateway_types)
                or path in gateway_files
                or (path, row["symbol"]) in gateway_symbols
                or re.search(r"'ca-(?:proxy|pegw)-", row["_definition"])
                else "app"
            )
            for row in rows
        }

        def gateway_binding(name: str, seen: set[str]) -> bool:
            if name in seen:
                return False
            if owners.get(name) == "gateway":
                return True
            return any(gateway_binding(item, seen | {name}) for item in bindings.get(name, ()))

        for row in rows:
            if row["scope"] and row["symbol"] not in allowed_children and gateway_binding(row["scope"], set()):
                owners[row["symbol"]] = "gateway"
            # A computed scope cannot evade the symbolic-parent check.
            if row["scope"] and row["symbol"] not in allowed_children and any(
                prefix in row["_definition"].casefold() for prefix in gateway_types
            ):
                owners[row["symbol"]] = "gateway"
            if row["type"].casefold() == "microsoft.authorization/roledefinitions" and any(
                prefix in row["_definition"].casefold() for prefix in gateway_types
            ):
                owners[row["symbol"]] = "gateway"
            owner = owners[row["symbol"]]
            if not row["existing"] and (owner == "gateway" or (path in gateway_files and row["symbol"] not in allowed_children)):
                errors.append(f"{path}:{row['line']}: gateway-owned write: {row['symbol']} ({row['type']})")
            if not row["existing"] and row["type"].casefold() == "microsoft.resources/deployments":
                errors.append(f"{path}:{row['line']}: opaque nested deployment is not inspected")
            if not row["type"].casefold().startswith(gateway_types + app_types):
                errors.append(f"{path}:{row['line']}: unclassified resource type: {row['type']}")
            del row["_definition"]
            inventory.append({"file": path, **row, "owner": owner})
    return inventory, errors


def inspect_operations(sources: dict[str, str], policy: dict) -> tuple[list[dict], list[str]]:
    """Pin all operational entrypoints, including indirect/dynamic CLI dispatch."""
    approved = {row["file"]: row for row in policy["operationalSourceInventory"]}
    writers = policy["pendingGatewayAdoptionWriters"]
    errors = []
    rows = []
    for path, source in sorted(sources.items()):
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
        row = {"file": path, "sha256": digest}
        rows.append(row)
        if path not in approved:
            errors.append(f"{path}: unreviewed operational entrypoint (possible unlisted gateway writer)")
        elif approved[path]["sha256"] != digest:
            errors.append(f"{path}: operational source changed; review pending-adoption writer paths")
    for path in approved.keys() - sources.keys():
        errors.append(f"{path}: operational entrypoint removed; review adoption/retirement explicitly")
    for writer in writers + policy.get("appOperationalWriters", []):
        expected_status = "pending gateway adoption" if writer in writers else "app-owned"
        if writer["status"] != expected_status:
            errors.append(f"{writer['name']}: pending-adoption status required")
        source = sources.get(writer["file"], "")
        if writer["marker"] not in source:
            errors.append(f"{writer['name']}: writer operation anchor missing")
    for operation in policy.get("gatewayOwnedOperations", []):
        for marker in operation.get("forbiddenMarkers", []):
            for path, source in sorted(sources.items()):
                if marker.lower() in source.lower():
                    errors.append(f"{path}: gateway-owned operation '{operation['name']}' must not be performed by AI4IA")
    return rows, errors
