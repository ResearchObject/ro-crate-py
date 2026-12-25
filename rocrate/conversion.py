"""Offline snapshot conversion for attached and detached RO-Crate 1.2/1.3."""

from copy import deepcopy
import json
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit, unquote
import re
import shutil
import tempfile
import unicodedata

from .model import ContextEntity, DataEntity, Dataset, File, RootDataset
from .model.metadata import BASENAME
from .vocabs import RO_CRATE
from .utils import as_list
from .metadata import find_root_entity_id


def _absolute(value):
    if not isinstance(value, str) or re.search(r"[\s\\\x00-\x1f\x7f]|%(?![0-9A-Fa-f]{2})", value):
        raise ValueError(f"invalid absolute URI: {value!r}")
    parts = urlsplit(value)
    if not parts.scheme or (parts.scheme in {"https", "http"} and not parts.hostname):
        raise ValueError(f"expected an absolute URI: {value!r}")
    return value


def _base(uri):
    _absolute(uri)
    p = urlsplit(uri)
    if p.scheme not in {"http", "https"} or not p.path or p.path.endswith("/") or p.fragment:
        raise ValueError("metadata_uri must be an absolute HTTP(S) document URL without fragment")
    return uri


def _local(value):
    value = str(value)
    if not value or any(
        s in {"", ".", ".."}
        or s[-1:] in {".", " "}
        or re.fullmatch(
            r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])", s.split(".", 1)[0].rstrip(" ").upper()
        )
        for s in value.split("/")
    ):
        raise ValueError(f"invalid local path: {value!r}")
    if re.search(r'[<>:"|?*\\\x00-\x1f\x7f]', value):
        raise ValueError(f"invalid local path: {value!r}")
    return quote(value, safe="/")


def _rewrite(obj, resolve):
    if isinstance(obj, list):
        return [_rewrite(item, resolve) for item in obj]
    if isinstance(obj, dict):
        if "@context" in obj:
            raise ValueError("scoped JSON-LD contexts are not supported")
        if "@value" in obj:
            return deepcopy(obj)  # typed JSON literals are data, not linked nodes
        return {k: resolve(v) if k == "@id" else _rewrite(v, resolve) for k, v in obj.items()}
    return obj


def _append(props, key, value):
    vals = as_list(props[key]) if key in props else []
    if value not in vals and (not isinstance(value, str) or {"@id": value} not in vals):
        props[key] = vals + [value] if vals else value


def _check_context(context, profile):
    if isinstance(context, list):
        for part in context:
            _check_context(part, profile)
    elif isinstance(context, str):
        if context != profile + "/context":
            raise ValueError("external extension contexts require a JSON-LD processor")
    elif isinstance(context, dict):
        # Allow simple inline term definitions only. Keyword aliases, ID-indexed
        # containers and IRI coercions may hide references outside literal @id keys.
        if any(
            k.startswith("@") or not isinstance(v, str) or not v.startswith(("https://", "http://", "urn:"))
            for k, v in context.items()
        ):
            raise ValueError("complex JSON-LD term definitions require a JSON-LD processor")
    else:
        raise ValueError("unsupported JSON-LD context")


class _Directory(Dataset):
    def stream(self, chunk_size=8192):
        yield unquote(self.id), b""  # include empty, explicitly selected directories in ZIP output


def convert(crate, *, detach, metadata_uri=None, locations=None, files=None, directories=None, local_root=False):
    if crate.version not in {"1.2", "1.3"}:
        raise ValueError("snapshot conversion supports final RO-Crate 1.2 and 1.3 only")
    if metadata_uri is not None:
        _base(metadata_uri)
    locations, files, directories = map(dict, (locations or {}, files or {}, directories or {}))
    document = crate.metadata.generate()
    _check_context(document["@context"], crate.metadata.profile)
    graph = document["@graph"]
    prefixes = set(RO_CRATE["@context"])
    for part in as_list(document["@context"]):
        if isinstance(part, dict):
            prefixes.update(part)

    def reject_compact(value):
        prefix, sep, suffix = value.partition(":")
        if sep and prefix in prefixes and not suffix.startswith("//"):
            raise ValueError(f"expand compact IRI before conversion: {value!r}")

    root, descriptor = crate.root_dataset.id, crate.metadata.id
    ids = {n["@id"] for n in graph}
    if descriptor != BASENAME or root == descriptor or len(graph) != len(ids):
        raise ValueError("invalid root/descriptor or duplicate graph ID")
    validated = find_root_entity_id({n["@id"]: n for n in graph})
    if validated != (descriptor, root):
        raise ValueError("descriptor does not point to the crate's root")
    mapping = {descriptor: BASENAME}
    if detach:
        if metadata_uri is None:
            raise ValueError("detaching requires metadata_uri")
        if descriptor in locations or not locations.keys() <= ids:
            raise ValueError("locations must identify described entities other than the descriptor")
        mapping.update({old: _absolute(new) for old, new in locations.items()})
    else:
        if root.startswith("#") or not urlsplit(root).scheme:
            if not metadata_uri:
                raise ValueError("supply metadata_uri for a detached crate with a relative root")
        absolute_root = _absolute(root if urlsplit(root).scheme else urljoin(metadata_uri, root))
        mapping[root] = "./" if local_root else absolute_root
    local = {}
    paths = {BASENAME.casefold(): False}
    nodes = {n["@id"]: n for n in graph}
    for mapping_in, directory in ((files, False), (directories, True)):
        for old, value in mapping_in.items():
            if (
                old in mapping
                or old not in nodes
                or ("Dataset" if directory else "File") not in as_list(nodes[old].get("@type", []))
            ):
                raise ValueError(f"invalid or conflicting selection: {old}")
            _absolute(old)
            if directory:
                path, source = value, None
            else:
                if not isinstance(value, (tuple, list)) or len(value) != 2:
                    raise ValueError("files entries must be (local path, accepted source file) pairs")
                path, source = value
                source = Path(source)
                if not source.is_file():
                    raise ValueError(f"not a local regular file: {source}")
            new = _local(path)
            key = unicodedata.normalize("NFC", unquote(new)).casefold()
            if key in paths:
                raise ValueError(f"conflicting output path: {path}")
            paths[key] = directory
            mapping[old] = new + "/" if directory else new
            local[old] = source
    for path in paths:
        ancestors = path.split("/")[:-1]
        if any(paths.get("/".join(ancestors[:i])) is False for i in range(1, len(ancestors) + 1)):
            raise ValueError(f"output file is used as a directory: {path}")

    result = type(crate)(version=crate.version)
    owners = {}

    def resolve(old):
        if not isinstance(old, str) or not old:
            raise ValueError("empty or unsupported @id")
        reject_compact(old)
        if old in mapping:
            new = mapping[old]
        elif old.startswith("_:") or urlsplit(old).scheme:
            new = old
        elif metadata_uri:
            new = _absolute(urljoin(metadata_uri, old))
        elif old.startswith("#"):
            new = old
        else:
            raise ValueError(f"cannot resolve relative reference {old!r} without metadata_uri")
        reject_compact(new)
        key = result.resolve_id(new)
        if key in owners and owners[key] != old:
            raise ValueError(f"identifier collision: {owners[key]!r}, {old!r} -> {new!r}")
        owners[key] = old
        return new

    rewritten = [_rewrite(n, resolve) for n in graph]
    if detach:
        _append(rewritten[next(i for i, n in enumerate(graph) if n["@id"] == descriptor)], "contentUrl", metadata_uri)
    rootnode = next(n for n in rewritten if n["@id"] == resolve(root))
    entities = []
    captured = tempfile.TemporaryDirectory(prefix="rocrate-accepted-") if files else None
    try:
        result.metadata.extra_contexts = deepcopy(crate.metadata.extra_contexts)
        result.metadata.extra_terms = deepcopy(crate.metadata.extra_terms)
        for original, node in zip(graph, rewritten):
            old, new = original["@id"], node["@id"]
            if old == descriptor:
                entity = result.metadata
            elif old == root:
                entity = RootDataset(result, None if new == "./" else new)
            elif old in files:
                dest = Path(captured.name) / str(len(entities))
                shutil.copyfile(local[old], dest)
                size = node.get("contentSize")
                if size is not None and (not re.fullmatch(r"[0-9]+", str(size)) or int(size) != dest.stat().st_size):
                    raise ValueError(f"contentSize does not match accepted file {old}")
                entity = File(result, dest, unquote(new))
                _append(node, "contentUrl", old)
            elif old in directories:
                entity = _Directory(result, dest_path=unquote(new.rstrip("/")))
            elif "File" in as_list(node.get("@type", [])) and urlsplit(new).scheme:
                entity = File(result, new)
            elif isinstance(crate.get(old), DataEntity):
                # A reference, never a demand to retrieve or copy source files.
                entity = DataEntity(result, new)
            else:
                entity = ContextEntity(result, new)
            if entity.id != new:
                raise ValueError(f"identifier is not representable by this model: {new!r}")
            entity.properties().clear()
            entity.properties().update(node)
            entities.append(entity)
        if not detach:
            identifiers = as_list(rootnode.get("identifier", []))

            def identifies(v):
                if v == absolute_root:
                    return True
                if not isinstance(v, dict):
                    return False
                target = next((n for n in rewritten if n["@id"] == v.get("@id")), {})
                return target.get("value") == absolute_root or target.get("url") == absolute_root

            if not any(identifies(v) for v in identifiers):
                id_ = "#original-root-identifier"
                j = 1
                while result.resolve_id(id_) in owners:
                    j += 1
                    id_ = f"#original-root-identifier-{j}"
                prop = ContextEntity(
                    result, id_, {"@type": "PropertyValue", "value": absolute_root, "url": absolute_root}
                )
                entities.append(prop)
                _append(
                    next(e for e in entities if isinstance(e, RootDataset)).properties(), "identifier", {"@id": id_}
                )
        result._install_conversion(entities)
        result._accepted_payloads = captured  # owns immutable copies for the lifetime of this crate
        return result
    except BaseException:
        if captured:
            captured.cleanup()
        raise


def read_snapshot(cls, source):
    """Load an exact compact graph without legacy reader normalization or file discovery."""
    if isinstance(source, dict):
        doc = deepcopy(source)
    else:
        path = Path(source)
        if path.is_dir():
            path = path / BASENAME
        with path.open(encoding="utf-8") as handle:
            doc = json.load(handle)
    if set(doc) != {"@context", "@graph"} or not isinstance(doc["@graph"], list):
        raise ValueError("expected a compact RO-Crate document with @context and @graph")
    graph = doc["@graph"]
    nodes = {n["@id"]: n for n in graph}
    if len(nodes) != len(graph):
        raise ValueError("duplicate @id in graph")
    md, root = find_root_entity_id(nodes)
    profiles = [v.get("@id") for v in as_list(nodes[md].get("conformsTo", [])) if isinstance(v, dict)]
    versions = [v for v in ("1.2", "1.3") if "https://w3id.org/ro/crate/" + v in profiles]
    if len(versions) != 1 or md != BASENAME or root == md:
        raise ValueError("expected an unambiguous RO-Crate 1.2 or 1.3 descriptor")
    result = cls(version=versions[0])
    context = as_list(doc["@context"])
    if not context or context[0] != result.metadata.profile + "/context":
        raise ValueError("expected the matching standard context as first context")
    _check_context(context, result.metadata.profile)
    result.metadata.extra_contexts = deepcopy(context[1:])
    entities, keys = [], set()
    for n in graph:
        id_ = n["@id"]
        if not isinstance(id_, str) or not id_ or not n.get("@type"):
            raise ValueError("each graph entity needs an ID and a type")
        if id_ == md:
            e = result.metadata
        elif id_ == root:
            e = RootDataset(result, None if id_ == "./" else _absolute(id_))
        elif {"File", "Dataset"} & set(as_list(n["@type"])) and not id_.startswith("#"):
            e = DataEntity(result, id_)
        else:
            e = ContextEntity(result, id_)
        key = e.canonical_id()
        if e.id != id_ or key in keys:
            raise ValueError(f"identifier collision or unrepresentable ID: {id_!r}")
        keys.add(key)
        e.properties().clear()
        e.properties().update(n)
        entities.append(e)
    result._install_conversion(entities)
    return result
