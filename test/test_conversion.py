"""Offline RO-Crate package conversion and direct graph/byte-oracle tests."""

from copy import deepcopy
from pathlib import Path
import json
import zipfile
import pytest
from rocrate.rocrate import ROCrate

MD = "ro-crate-metadata.json"
BASE = "https://example.org/registered/study/"
DOC = BASE + MD
DATA = Path(__file__).parent / "test-data"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("conversion attempted network access")

    import socket

    monkeypatch.setattr(socket, "getaddrinfo", deny)
    monkeypatch.setattr(socket.socket, "connect", deny)


@pytest.mark.parametrize("version", ["1.2", "1.3"])
def test_publisher_fixture_and_snapshot(version, tmp_path, helpers):
    fixture = DATA / f"crate-{version}"
    doc = json.loads((fixture / MD).read_bytes())
    saved = deepcopy(doc)
    a = ROCrate.read_for_conversion(doc)
    d = a.to_detached(DOC)
    assert doc == saved == a.metadata.generate()
    assert d is not a
    fn = tmp_path / "sample-ro-crate-metadata.json"
    d.write_detached(fn)
    detached = json.loads(fn.read_bytes())
    graph = {n["@id"]: n for n in detached["@graph"]}
    helpers.check_crate(graph, BASE, {BASE + "data.csv"}, version)
    assert list(graph) == [MD, BASE, BASE + "data.csv", doc["@graph"][-1]["@id"]]
    assert graph[MD]["contentUrl"] == DOC
    assert list(tmp_path.iterdir()) == [fn]
    s = ROCrate.read_for_conversion(fn).to_attached()
    out = tmp_path / "snapshot"
    s.write(out)
    assert list(out.iterdir()) == [out / MD]
    assert ROCrate(out).root_dataset.id == BASE
    assert s.root_dataset["identifier"]["value"] == BASE
    assert s.get(BASE + "data.csv").properties() == d.get(BASE + "data.csv").properties()
    # All original metadata survives except the explicitly changed identity links.
    assert s.root_dataset["name"] == a.root_dataset["name"]
    assert s.root_dataset["license"].id == a.root_dataset["license"].id


@pytest.mark.parametrize("version", ["1.2", "1.3"])
def test_accepted_copy_and_native_reopen(tmp_path, version):
    fixture = DATA / f"crate-{version}"
    expected = (fixture / "data.csv").read_bytes()
    source = tmp_path / "accepted.csv"
    source.write_bytes(expected)
    d = ROCrate(fixture).to_detached(DOC)
    f = BASE + "data.csv"
    d.get(f)["contentSize"] = str(len(expected))
    d.get(f)["contentUrl"] = ["https://old.example/x", "https://old.example/y"]
    a = d.to_attached(files={f: ("δ lab/data #%.csv", source)}, local_root=True)
    source.write_bytes(b"changed after acceptance")
    node = a.get("%CE%B4%20lab/data%20%23%25.csv")
    assert node["contentUrl"] == ["https://old.example/x", "https://old.example/y", f]
    assert a.root_dataset["identifier"]["url"] == BASE
    for i in range(2):
        folder = tmp_path / f"attached{i}"
        a.write(folder)
        assert (folder / "δ lab/data #%.csv").read_bytes() == expected
        assert len([p for p in folder.rglob("*") if p.is_file()]) == 2
        assert ROCrate(folder).get(node.id)["contentSize"] == str(len(expected))
        z = tmp_path / f"copy{i}.zip"
        a.write_zip(z)
        with zipfile.ZipFile(z) as archive:
            assert sorted(archive.namelist()) == sorted([MD, "δ lab/data #%.csv"])
            assert archive.read("δ lab/data #%.csv") == expected
        assert ROCrate(z).root_dataset.id == "./"


def test_order_cycles_unlisted_refs_literals_identity():
    graph = json.loads((DATA / "crate-1.3" / MD).read_bytes())
    root, f = graph["@graph"][1:3]
    root["author"] = {"@id": "#person"}
    f["description"] = "data.csv"
    f["sameAs"] = [{"@id": "not-in-graph.txt"}, {"@id": "urn:other:0001"}]
    f["extra"] = {"@value": {"@id": "not-an-id"}, "@type": "@json"}
    graph["@context"] = [graph["@context"], {"extra": "https://example.org/extension"}]
    person = {"@id": "#person", "@type": "Person", "subjectOf": {"@id": "./"}}
    graph["@graph"].insert(0, person)
    a = ROCrate.read_for_conversion(graph)
    d = a.to_detached(DOC, locations={"data.csv": "https://mirror.test/version1.csv"})
    assert [e.id for e in d.get_entities()][:4] == [DOC + "#person", MD, BASE, "https://mirror.test/version1.csv"]
    assert d.root_dataset["author"]["subjectOf"] is d.root_dataset
    f2 = d.get("https://mirror.test/version1.csv").properties()
    assert f2["sameAs"] == [{"@id": BASE + "not-in-graph.txt"}, {"@id": "urn:other:0001"}]
    assert f2["extra"] == f["extra"] and f2["description"] == "data.csv"
    d.get(DOC + "#person")["name"] = "copy only"
    assert a.metadata.generate() == graph


def test_directory_nested_empty_zero(tmp_path):
    a = ROCrate.read_for_conversion(DATA / "crate-1.3")
    a.root_dataset.properties()["hasPart"] = {"@id": "folder/"}
    doc = a.metadata.generate()
    doc["@graph"].append({"@id": "folder/", "@type": "Dataset", "hasPart": {"@id": "data.csv"}})
    v = ROCrate.read_for_conversion(doc).to_detached(DOC)
    f = tmp_path / "empty"
    f.write_bytes(b"")
    r = v.to_attached(files={BASE + "data.csv": ("sub/f", f)}, directories={BASE + "folder/": "sub"})
    assert r.root_dataset.properties()["hasPart"] == {"@id": "sub/"}
    assert r.get("sub/").properties()["hasPart"] == {"@id": "sub/f"}
    z = tmp_path / "a.zip"
    r.write_zip(z)
    with zipfile.ZipFile(z) as t:
        assert sorted(t.namelist()) == sorted([MD, "sub/", "sub/f"])
        assert t.read("sub/f") == b""


@pytest.mark.parametrize(
    "path", ["../out", "/out", "a//b", "x.", "NUL", "c:drive", "x\\y", MD, "RO-CRATE-METADATA.JSON", MD + "/child"]
)
def test_invalid_path(tmp_path, path):
    d = ROCrate.read_for_conversion(DATA / "crate-1.2").to_detached(DOC)
    with pytest.raises(ValueError):
        d.to_attached(files={BASE + "data.csv": (path, DATA / "crate-1.2" / "data.csv")})


@pytest.mark.parametrize(
    "kwargs",
    [
        {"locations": {"data.csv": "https://example.org/registered/study/"}},
        {"locations": {MD: "https://new.example/metadata"}},
        {"locations": {"missing": "https://new.example/file"}},
        {"locations": {"data.csv": "relative/file"}},
    ],
)
def test_broken_map(kwargs):
    a = ROCrate.read_for_conversion(DATA / "crate-1.2")
    with pytest.raises(ValueError):
        a.to_detached(DOC, **kwargs)


def test_version_size_and_kind_errors(tmp_path):
    with pytest.raises(ValueError, match="1.2"):
        ROCrate(version="1.1").to_detached(DOC)
    d = ROCrate.read_for_conversion(DATA / "crate-1.3").to_detached(DOC)
    f = BASE + "data.csv"
    d.get(f)["contentSize"] = "2"
    with pytest.raises(ValueError, match="contentSize"):
        d.to_attached(files={f: ("f", DATA / "crate-1.3" / "data.csv")})
    with pytest.raises(ValueError):
        d.to_attached(directories={f: "directory"})
    with pytest.raises(ValueError):
        d.to_attached(files={f: ("f", tmp_path / "nonexistent")})


def test_context_and_duplicates():
    doc = json.loads((DATA / "crate-1.3" / MD).read_bytes())
    doc["@context"] = [doc["@context"], {"@base": "https://unrelated.example"}]
    with pytest.raises(ValueError):
        ROCrate.read_for_conversion(doc)
    doc["@context"] = doc["@context"][0]
    doc["@graph"].append(doc["@graph"][0])
    with pytest.raises(ValueError):
        ROCrate.read_for_conversion(doc)


def test_relative_detached_requires_context():
    a = ROCrate.read_for_conversion(DATA / "crate-1.2")
    with pytest.raises(ValueError, match="metadata_uri"):
        a.to_attached()
    s = a.to_attached(metadata_uri=DOC)
    assert s.root_dataset.id == BASE
    assert s.get(BASE + "data.csv")


def test_empty_directory_zip(tmp_path):
    a = ROCrate()
    from rocrate.model import Dataset

    a.add(Dataset(a, dest_path="no-files"))
    d = a.to_detached(DOC)
    s = d.to_attached(directories={BASE + "no-files/": "empty"})
    s.write(tmp_path / "folder")
    assert (tmp_path / "folder" / "empty").is_dir()
    s.write_zip(tmp_path / "f.zip")
    with zipfile.ZipFile(tmp_path / "f.zip") as z:
        assert z.getinfo("empty/").is_dir()


@pytest.mark.parametrize(
    "definition",
    [
        {"aliasID": {"@id": "@id"}},
        {"map": {"@id": "https://ex.example/k", "@container": "@id"}},
        {"idKey": "@id"},
        {"@vocab": "https://ex.example/"},
        {"idKey": {"@type": "@id"}},
        {"@version": 1.1},
        {"@base": "https://ex.example/"},
    ],
)
def test_no_implicit_context_ids(definition):
    doc = json.loads((DATA / "crate-1.3" / MD).read_bytes())
    doc["@context"] = [doc["@context"], definition]
    with pytest.raises(ValueError):
        ROCrate.read_for_conversion(doc)


def test_mutated_descriptor_rejected():
    a = ROCrate()
    a.metadata.properties()["@type"] = "Person"
    with pytest.raises(ValueError):
        a.to_detached(DOC)


@pytest.mark.parametrize("prefix", ["schema", "localVocabulary"])
def test_compact_identifiers_cannot_collide(prefix):
    doc = json.loads((DATA / "crate-1.3" / MD).read_bytes())
    doc["@context"] = [doc["@context"], {"localVocabulary": "http://schema.org/"}]
    doc["@graph"].append({"@id": prefix + ":fielditem", "@type": "Person"})
    with pytest.raises(ValueError, match="compact IRI"):
        ROCrate.read_for_conversion(doc).to_detached(DOC, locations={"data.csv": "http://schema.org/fielditem"})
