# Copyright 2019-2026 The University of Manchester, UK
# Copyright 2020-2026 Vlaams Instituut voor Biotechnologie (VIB), BE
# Copyright 2020-2026 Barcelona Supercomputing Center (BSC), ES
# Copyright 2020-2026 Center for Advanced Studies, Research and Development in Sardinia (CRS4), IT
# Copyright 2022-2026 École Polytechnique Fédérale de Lausanne, CH
# Copyright 2024-2026 Data Centre, SciLifeLab, SE
# Copyright 2024-2026 National Institute of Informatics (NII), JP
# Copyright 2025-2026 Senckenberg Society for Nature Research (SGN), DE
# Copyright 2025-2026 European Molecular Biology Laboratory (EMBL), Heidelberg, DE
# Copyright 2026 Spanish National Research Council (CSIC), ES
# Copyright 2026 Helmholtz-Zentrum Dresden-Rossendorf (HZDR), DE
# Copyright 2026 Deng Qi
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import errno
from typing import cast
import uuid
import zipfile
import atexit
import os
import re
import shutil
import tempfile
import warnings

from collections import OrderedDict
from pathlib import Path
from urllib.parse import urljoin, unquote

from .memory_buffer import MemoryBuffer
from .model import (
    ComputationalWorkflow,
    ComputerLanguage,
    ContextEntity,
    DataEntity,
    Dataset,
    Entity,
    File,
    FileOrDir,
    Metadata,
    Preview,
    RootDataset,
    SoftwareApplication,
    TestDefinition,
    TestInstance,
    TestService,
    TestSuite,
    WorkflowDescription,
)
from .model.metadata import (
    WROC_VERSION_MAP,
    DEFAULT_WROC_VERSION,
    WROC_PROFILE_BASE,
    WTROC_VERSION_MAP,
    DEFAULT_WTROC_VERSION,
    WTROC_PROFILE_BASE,
    WTROC_CONTEXT,
    DEFAULT_VERSION,
    BASENAME,
    LEGACY_BASENAME,
)
from .model.computationalworkflow import galaxy_to_abstract_cwl
from .model.computerlanguage import get_lang
from .model.testservice import get_service
from .model.softwareapplication import get_app

from .utils import is_url, subclasses, get_norm_value, walk, as_list, Mode
from .metadata import read_metadata, find_root_entity_id


DATA_ENTITY_TYPES = {"File", "Dataset"}
PRE_1_2 = re.compile(r"1\.[01].*")


def is_data_entity(entity):
    if entity["@id"].startswith("#"):
        return False
    return DATA_ENTITY_TYPES.intersection(as_list(entity.get("@type", [])))


def pick_type(json_entity, type_map, fallback=None, load_subcrates=False):
    try:
        t = json_entity["@type"]
    except KeyError:
        raise ValueError(f'entity {json_entity["@id"]!r} has no @type')
    types = {_.strip() for _ in set(t if isinstance(t, list) else [t])}

    entity_class = None
    for name, c in type_map.items():
        if name in types:
            entity_class = c
            break

    if not entity_class:
        return fallback

    if entity_class is Dataset:

        # Check if the dataset is a Subcrate
        # i.e it has a conformsTo entry matching a RO-Crate profile
        # TODO find a better way to check the profiles?
        if load_subcrates and (list_profiles := get_norm_value(json_entity, "conformsTo")):

            for profile_ref in list_profiles:
                if profile_ref.startswith("https://w3id.org/ro/crate"):
                    return Subcrate

        return Dataset

    else:
        return entity_class


def get_version(metadata_properties):
    for uri in get_norm_value(metadata_properties, "conformsTo"):
        base_uri, version = uri.rsplit("/", 1)
        if base_uri.startswith("https://w3id.org/ro/crate"):
            return version
    return None


class ROCrate():

    def __init__(self,
                 source=None,
                 gen_preview=False,
                 init=False, exclude=None,
                 version=DEFAULT_VERSION,
                 load_subcrates=False,
                 root_dataset_id=None):
        self.mode = None
        self.source = source
        self.exclude = exclude
        self.load_subcrates = load_subcrates
        self.__entity_map = {}
        self.__subcrate_map = {}  # speed up subcrate lookup for dereference
        # Data entities explicitly removed from this instance. Their paths are
        # not copied back from a directory source by write() / write_zip().
        self.__deleted_paths = set()
        # canonical id -> {(output dir, path relative to it)} for files written
        # by this instance, so that delete(cleanup=True) only removes files
        # that this crate actually wrote.
        self.__written = {}
        # TODO: add this as @base in the context? At least when loading
        # from zip
        self.uuid = uuid.uuid4()
        self.arcp_base_uri = f"arcp://uuid,{self.uuid}/"
        self.preview = None
        if gen_preview:
            self.add(Preview(self))
        if not source:
            self.mode = Mode.CREATE
            if root_dataset_id is not None:
                if root_dataset_id != "./" and not is_url(root_dataset_id):
                    raise ValueError("the root dataset id must be either ./ or an absolute URI")
            # add md before rde so that rde can do self.crate.version
            md = self.add(Metadata(self, version=version))
            rde = self.add(RootDataset(self, root_dataset_id))
            md["about"] = rde
        elif init:
            self.mode = Mode.INIT
            if isinstance(source, dict):
                raise ValueError("parameter 'init' is not compatible with a dict source")
            self.__init_from_tree(source, gen_preview=gen_preview, version=version)
        else:
            self.mode = Mode.READ
            source = self.__read(source, gen_preview=gen_preview)
        # in the zip case, self.source is the extracted dir
        self.source = source

    def __init_from_tree(self, top_dir, gen_preview=False, version=DEFAULT_VERSION):
        top_dir = Path(top_dir)
        if not top_dir.is_dir():
            raise NotADirectoryError(errno.ENOTDIR, f"'{top_dir}': not a directory")
        self.add(Metadata(self, version=version))
        self.add(RootDataset(self))
        for root, dirs, files in walk(top_dir, exclude=self.exclude):
            root = Path(root)
            for name in dirs:
                source = root / name
                self.add_dataset(source, source.relative_to(top_dir))
            for name in files:
                source = root / name
                if source == top_dir / BASENAME or source == top_dir / LEGACY_BASENAME:
                    continue
                if source != top_dir / Preview.BASENAME:
                    self.add_file(source, source.relative_to(top_dir))
                elif not gen_preview:
                    self.add(Preview(self, source))

    def __read(self, source, gen_preview=False):
        if isinstance(source, dict) or is_url(str(source)):
            metadata_path = source
        else:
            source = Path(source)
            if not source.exists():
                raise FileNotFoundError(errno.ENOENT, f"'{source}' not found")
            if zipfile.is_zipfile(source):
                zip_path = tempfile.mkdtemp(prefix="rocrate_")
                atexit.register(shutil.rmtree, zip_path)
                with zipfile.ZipFile(source, "r") as zf:
                    zf.extractall(zip_path)
                source = Path(zip_path)
            if source.is_file():
                metadata_path = source
            else:
                metadata_path = source / BASENAME
                if not metadata_path.is_file():
                    metadata_path = source / LEGACY_BASENAME
                if not metadata_path.is_file():
                    raise ValueError(f"Not a valid RO-Crate: missing {BASENAME}")
        _, entities = read_metadata(metadata_path)
        self.__read_data_entities(entities, source, gen_preview)
        self.__read_contextual_entities(entities)
        return source

    def __read_data_entities(self, entities, source, gen_preview):
        if isinstance(source, dict):
            source = Path("")
        elif is_url(str(source)):
            source = source.rsplit("/", 1)[0] + "/"
        metadata_id, root_id = find_root_entity_id(entities)
        root_entity = entities.pop(root_id)
        assert root_id == root_entity.pop('@id')
        parts = as_list(root_entity.pop('hasPart', []))
        metadata_properties = entities.pop(metadata_id)
        version = get_version(metadata_properties) or DEFAULT_VERSION
        self.add(Metadata(self, metadata_id, properties=metadata_properties, version=version))
        self.add(RootDataset(self, root_id, properties=root_entity))
        self.metadata["about"] = self.root_dataset

        preview_entity = entities.pop(Preview.BASENAME, None)
        if preview_entity and not gen_preview:
            if is_url(str(source)):
                preview_source = source + Preview.BASENAME
            elif source.is_file():
                preview_source = source.parent / Preview.BASENAME
            else:
                preview_source = source / Preview.BASENAME
            self.add(Preview(self, preview_source, properties=preview_entity))
        self.__add_parts(parts, entities, source)

    def __add_parts(self, parts, entities, source):
        """
        Add entities to the crate from a list of entities id and Entity object.

        :param self: Description
        :param parts: a list of dicts (one dict per entity) in the form {@id : "entity_id"}
        :param entities: a dict with the full list of entities information as in the hasPart of the root dataset of the crate.
        :param source: Description
        """
        type_map = OrderedDict((_.__name__, _) for _ in subclasses(FileOrDir))
        for ref in parts:
            id_ = ref['@id']
            if id_ not in entities:
                continue
            if not PRE_1_2.match(self.version):
                if not is_data_entity(entities[id_]):
                    continue
            entity = entities.pop(id_)
            assert id_ == entity.pop('@id')
            cls = pick_type(entity, type_map, fallback=DataEntity, load_subcrates=self.load_subcrates)

            if cls is Subcrate:

                if is_url(id_):
                    instance = Subcrate(self, source=id_, properties=entity)
                elif is_url(str(source)):
                    instance = Subcrate(self, source + id_, id_, properties=entity)
                elif source.is_file():
                    instance = Subcrate(self, source.parent / unquote(id_), id_, properties=entity)
                else:
                    instance = Subcrate(self, source=source / unquote(id_), properties=entity)

            elif cls is DataEntity:
                instance = DataEntity(self, identifier=id_, properties=entity)

            else:
                # cls is either a File or a Dataset (Directory)
                if is_url(id_):
                    instance = cls(self, id_, properties=entity)
                elif is_url(str(source)):
                    instance = cls(self, source + id_, id_, properties=entity)
                elif source.is_file():
                    instance = cls(self, source.parent / unquote(id_), id_, properties=entity)
                else:
                    instance = cls(self, source / unquote(id_), id_, properties=entity)
            self.add(instance)
            if instance.type == "Dataset":
                # for Subcrate, type is currently Dataset too,
                # but the hasPart is not populated yet only once accessing a subcrate element (lazy loading)
                self.__add_parts(as_list(entity.get("hasPart", [])), entities, source)

    def __read_contextual_entities(self, entities):
        type_map = {_.__name__: _ for _ in subclasses(ContextEntity)}
        for identifier, entity in entities.items():
            if is_data_entity(entity):
                id_ = entity['@id']
                if not PRE_1_2.match(self.version):
                    raise ValueError(f"'{id_}' is a data entity but it's not linked to from the root dataset's hasPart")
                else:
                    warnings.warn(f"'{id_}' looks like a data entity but it's not listed in the root dataset's hasPart")
            assert identifier == entity.pop('@id')
            cls = pick_type(entity, type_map, fallback=ContextEntity)
            self.add(cls(self, identifier, entity))

    @property
    def default_entities(self):
        return [e for e in self.__entity_map.values()
                if isinstance(e, (RootDataset, Metadata, Preview))]

    @property
    def data_entities(self):
        return [e for e in self.__entity_map.values()
                if not isinstance(e, (RootDataset, Metadata, Preview))
                and hasattr(e, "write")]

    @property
    def contextual_entities(self):
        return [e for e in self.__entity_map.values()
                if not isinstance(e, (RootDataset, Metadata, Preview))
                and not hasattr(e, "write")]

    @property
    def subcrate_entities(self):
        return [e for e in self.__subcrate_map.values()]

    @property
    def name(self):
        return self.root_dataset.get('name')

    @name.setter
    def name(self, value):
        self.root_dataset['name'] = value

    @property
    def datePublished(self):
        return self.root_dataset.datePublished

    @datePublished.setter
    def datePublished(self, value):
        self.root_dataset.datePublished = value

    @property
    def creator(self):
        return self.root_dataset.get('creator')

    @creator.setter
    def creator(self, value):
        self.root_dataset['creator'] = value

    @property
    def license(self):
        return self.root_dataset.get('license')

    @license.setter
    def license(self, value):
        self.root_dataset['license'] = value

    @property
    def description(self):
        return self.root_dataset.get('description')

    @description.setter
    def description(self, value):
        self.root_dataset['description'] = value

    @property
    def keywords(self):
        return self.root_dataset.get('keywords')

    @keywords.setter
    def keywords(self, value):
        self.root_dataset['keywords'] = value

    @property
    def publisher(self):
        return self.root_dataset.get('publisher')

    @publisher.setter
    def publisher(self, value):
        self.root_dataset['publisher'] = value

    @property
    def isBasedOn(self):
        return self.root_dataset.get('isBasedOn')

    @isBasedOn.setter
    def isBasedOn(self, value):
        self.root_dataset['isBasedOn'] = value

    @property
    def image(self):
        return self.root_dataset.get('image')

    @image.setter
    def image(self, value):
        self.root_dataset['image'] = value

    @property
    def creativeWorkStatus(self):
        return self.root_dataset.get('creativeWorkStatus')

    @creativeWorkStatus.setter
    def creativeWorkStatus(self, value):
        self.root_dataset['creativeWorkStatus'] = value

    @property
    def mainEntity(self):
        return self.root_dataset.get('mainEntity')

    @mainEntity.setter
    def mainEntity(self, value):
        self.root_dataset['mainEntity'] = value

    @property
    def version(self):
        return self.metadata.version

    @property
    def test_dir(self):
        rval = self.dereference("test")
        if rval and "Dataset" in rval.type:
            return rval
        return None

    @property
    def examples_dir(self):
        rval = self.dereference("examples")
        if rval and "Dataset" in rval.type:
            return rval
        return None

    @property
    def test_suites(self):
        mentions = [_ for _ in self.root_dataset.get('mentions', []) if isinstance(_, TestSuite)]
        about = [_ for _ in self.root_dataset.get('about', []) if isinstance(_, TestSuite)]
        if self.test_dir:
            legacy_about = [_ for _ in self.test_dir.get('about', []) if isinstance(_, TestSuite)]
            about += legacy_about
        return list(set(mentions + about))  # remove any duplicate refs

    def resolve_id(self, id_):
        if not is_url(id_):
            id_ = urljoin(self.arcp_base_uri, id_)  # also does path normalization
        return id_.rstrip("/")

    def get_entities(self):
        return self.__entity_map.values()

    def _get_root_jsonld(self):
        self.root_dataset.properties()

    def __contains__(self, entity_id):
        canonical_id = self.resolve_id(entity_id)
        return canonical_id in self.__entity_map

    def dereference(self, entity_id, default=None):
        canonical_id = self.resolve_id(entity_id)

        if canonical_id in self.__entity_map:
            return self.__entity_map[canonical_id]

        for subcrate_entity in self.subcrate_entities:

            # check if the entity_id might be within a subcrate
            # i.e entity_id would start with a subcrate id e.g subcrate/subfile.txt
            if entity_id.startswith(subcrate_entity.id):

                # replace id of subcrate to use get in the subcrate
                # subcrate/subfile.txt --> subfile.txt
                # dont use replace, as it could replace in the middle of the id
                entity_id_in_subcrate = entity_id[len(subcrate_entity.id):]

                return subcrate_entity.get_crate().get(entity_id_in_subcrate, default=default)

        # fallback
        return default

    get = dereference

    def get_by_type(self, type_, exact=False):
        type_ = set(as_list(type_))
        if exact:
            return [_ for _ in self.get_entities() if type_ == set(as_list(_.type))]
        else:
            return [_ for _ in self.get_entities() if type_ <= set(as_list(_.type))]

    def add_file(
            self,
            source=None,
            dest_path=None,
            fetch_remote=False,
            validate_url=False,
            properties=None,
            record_size=False
    ):
        return self.add(File(
            self,
            source=source,
            dest_path=dest_path,
            fetch_remote=fetch_remote,
            validate_url=validate_url,
            properties=properties,
            record_size=record_size
        ))

    def add_dataset(
            self,
            source=None,
            dest_path=None,
            fetch_remote=False,
            validate_url=False,
            properties=None
    ):
        return self.add(Dataset(
            self,
            source=source,
            dest_path=dest_path,
            fetch_remote=fetch_remote,
            validate_url=validate_url,
            properties=properties
        ))

    def add_subcrate(
            self,
            source=None,
            dest_path=None,
            fetch_remote=False,
            validate_url=False,
            properties=None
    ):
        return self.add(Subcrate(
            self,
            source=source,
            dest_path=dest_path,
            fetch_remote=fetch_remote,
            validate_url=validate_url,
            properties=properties
        ))

    add_directory = add_dataset

    def add_tree(self, source, dest_path=None, properties=None):
        if not source:
            raise ValueError("source must refer to an existing local directory")
        top = self.add_dataset(source, dest_path=dest_path)
        dest_path = Path(top.id).as_posix()
        for e in os.scandir(source):
            dest = dest_path / Path(e.path).relative_to(source)
            if e.is_file():
                file_ = self.add_file(source=e.path, dest_path=dest)
                top.append_to("hasPart", file_)
            if e.is_dir():
                dir_ = self.add_tree(e.path, dest_path=dest)
                top.append_to("hasPart", dir_)
        return top

    def add(self, *entities):
        """\
        Add one or more entities to this RO-Crate.

        If an entity with the same (canonical) id is already present in the
        crate, it will be replaced (as in Python dictionaries).

        Note that, according to the specs, "The RO-Crate Metadata JSON @graph
        MUST NOT list multiple entities with the same @id; behaviour of
        consumers of an RO-Crate encountering multiple entities with the same
        @id is undefined". In practice, due to the replacement semantics, the
        entity for a given id is the last one added to the crate with that id.
        """
        for e in entities:
            key = e.canonical_id()
            rel_path = self._entity_relative_path(e)
            if rel_path is not None:
                self.__deleted_paths.discard(rel_path)
            if isinstance(e, RootDataset):
                self.root_dataset = e
            elif isinstance(e, Metadata):
                self.metadata = e
            elif isinstance(e, Preview):
                self.preview = e
            elif hasattr(e, "write"):
                if key not in self.__entity_map:
                    self.root_dataset.append_to("hasPart", e)
            self.__entity_map[key] = e
            if isinstance(e, Subcrate):
                self.__subcrate_map[key] = e
        return entities[0] if len(entities) == 1 else entities

    @staticmethod
    def _entity_relative_path(entity):
        """\
        Return the unquoted, crate-relative path for a file or directory.

        Return None for entities whose @id is not a local relative path (for
        instance URLs) or contains parent directory components.
        """
        if not isinstance(entity, FileOrDir):
            return None
        id_ = unquote(entity.id).rstrip("/")
        if not id_ or is_url(id_):
            return None
        path = Path(id_)
        if path.is_absolute() or ".." in path.parts:
            return None
        return path.as_posix()

    def _is_deleted_path(self, rel_path):
        rel_path = Path(rel_path).as_posix().strip("/")
        if rel_path in self.__deleted_paths:
            return True
        return any(rel_path.startswith(_ + "/") for _ in self.__deleted_paths)

    def _record_written_file(self, entity, base_path, out_path):
        base = Path(os.path.abspath(base_path))
        out = Path(os.path.abspath(out_path))
        try:
            rel_path = out.relative_to(base)
            # do not record paths that escape the output directory via symlinks
            resolved_base = base.resolve()
            out.resolve().relative_to(resolved_base)
        except (OSError, RuntimeError, ValueError):
            return
        self.__written.setdefault(entity.canonical_id(), set()).add(
            (str(base), rel_path.as_posix(), str(resolved_base))
        )

    def _remove_written_files(self, canonical_id):
        for base, rel_path, resolved_base in self.__written.get(canonical_id, ()):
            base_path = Path(base)
            path = base_path / rel_path
            try:
                # make sure the output directory has not been retargeted via
                # a symlink since the file was written
                if base_path.resolve() != Path(resolved_base):
                    continue
                if path.is_symlink():
                    continue
                resolved = path.resolve()
                resolved.relative_to(Path(resolved_base))
            except (OSError, RuntimeError, ValueError):
                continue
            try:
                resolved.unlink()
            except FileNotFoundError:
                pass
            except OSError as e:
                warnings.warn(f"could not remove {resolved}: {e}")

    def delete(self, *entities, cleanup=False):
        """\
        Delete one or more entities from this RO-Crate.

        Note that the crate could be left in an inconsistent state as a result
        of calling this method, since neither entities pointing to the deleted
        ones nor entities pointed to by the deleted ones are modified.

        Data entities removed with this method are not copied back into new
        outputs by the "unlisted files" logic of ``write`` and ``write_zip``,
        even if the crate has a directory source.

        :param cleanup: if True, also remove the files that this crate has
            written to output directories for the deleted entities. Only
            regular files inside output directories used by this crate
            instance are removed; symlinks, paths outside those directories
            and files this crate has not written are left alone. Defaults to
            False.
        """
        for e in entities:
            if not isinstance(e, Entity):
                e = self.dereference(e)
            if not e:
                continue
            if e is self.root_dataset:
                raise ValueError("cannot delete the root data entity")
            if e is self.metadata:
                raise ValueError("cannot delete the metadata entity")
            if e is self.preview:
                self.preview = None
            elif hasattr(e, "write"):
                self.root_dataset["hasPart"] = [_ for _ in self.root_dataset.get("hasPart", []) if _ != e]
                if not self.root_dataset["hasPart"]:
                    del self.root_dataset._jsonld["hasPart"]
                rel_path = self._entity_relative_path(e)
                if rel_path is not None:
                    self.__deleted_paths.add(rel_path)
                if cleanup and isinstance(e, File):
                    self._remove_written_files(e.canonical_id())
            self.__entity_map.pop(e.canonical_id(), None)
            self.__subcrate_map.pop(e.canonical_id(), None)

    def _copy_unlisted(self, top, base_path):
        for root, dirs, files in walk(top, exclude=self.exclude):
            root = Path(root)
            for name in dirs:
                source = root / name
                rel = source.relative_to(top)
                if self._is_deleted_path(rel):
                    continue
                dest = base_path / rel
                dest.mkdir(parents=True, exist_ok=True)
            for name in files:
                source = root / name
                rel = source.relative_to(top)
                if self._is_deleted_path(rel):
                    continue
                if str(rel) not in self:
                    dest = base_path / rel
                    if not dest.exists() or not dest.samefile(source):
                        shutil.copyfile(source, dest)

    def write(self, base_path):
        base_path = Path(base_path)
        base_path.mkdir(parents=True, exist_ok=True)
        if self.source and not isinstance(self.source, dict) and Path(self.source).is_dir():
            self._copy_unlisted(self.source, base_path)
        for writable_entity in self.data_entities + self.default_entities:
            out_path = writable_entity.write(base_path)
            if isinstance(writable_entity, File) and out_path is not None:
                self._record_written_file(writable_entity, base_path, out_path)

    write_crate = write  # backwards compatibility

    def write_zip(self, out_path):
        out_path = Path(out_path)
        with open(out_path, "wb") as f:
            for chunk in self._stream_zip(out_path=out_path):
                f.write(chunk)
        return out_path

    def write_detached(self, metadata_path):
        self.metadata.write_detached(metadata_path)

    def stream_zip(self, chunk_size=8192):
        """ Create a stream of bytes representing the RO-Crate as a ZIP file. """
        yield from self._stream_zip(chunk_size=chunk_size)

    def _stream_zip(self, chunk_size=8192, out_path=None):
        """ Create a stream of bytes representing the RO-Crate as a ZIP file.
        The out_path argument is used to exclude the file from the ZIP stream if the output is inside the crate folder
        and can be omitted if the stream is not written into a file inside the crate dir.
        """
        with MemoryBuffer() as buffer:
            with zipfile.ZipFile(buffer, mode='w', compression=zipfile.ZIP_DEFLATED) as archive:
                for writeable_entity in self.data_entities + self.default_entities:
                    current_file_path, current_out_file = None, None
                    for path, chunk in writeable_entity.stream(chunk_size=chunk_size):
                        if path != current_file_path:
                            if current_out_file:
                                current_out_file.close()
                            current_file_path = path
                            current_out_file = archive.open(path, mode='w', force_zip64=True)
                        current_out_file.write(chunk)
                        while len(buffer) >= chunk_size:
                            yield buffer.read(chunk_size)
                    if current_out_file:
                        current_out_file.close()

                # add additional unlisted files to stream
                listed_files = [archived_file for archived_file in archive.namelist()]
                for root, dirs, files in walk(str(self.source), exclude=self.exclude):
                    for name in files:
                        source = Path(root) / name

                        # ignore out_path to not include a zip in itself
                        if out_path and out_path.samefile(source):
                            continue

                        rel = source.relative_to(self.source)
                        if self._is_deleted_path(rel):
                            continue
                        if str(rel) not in self and not str(rel) in listed_files:
                            with archive.open(str(rel), mode='w') as out_file, open(source, 'rb') as in_file:
                                while chunk := in_file.read(chunk_size):
                                    out_file.write(chunk)
                                    while len(buffer) >= chunk_size:
                                        yield buffer.read(chunk_size)

            while chunk := buffer.read(chunk_size):
                yield chunk

    def _all_streams(self, chunk_size=8192):
        for writeable_entity in self.data_entities + self.default_entities:
            yield from writeable_entity.stream(chunk_size=chunk_size)

    def _add_wroc_profile(self):
        wroc_version = WROC_VERSION_MAP.get(self.version)
        if wroc_version is None:
            warnings.warn(f"RO-Crate version '{self.version}' is not compatible with Workflow RO-Crate")
            wroc_version = DEFAULT_WROC_VERSION
        profile_id = f"{WROC_PROFILE_BASE}/{wroc_version}"
        if wroc_version == "1.0":
            profiles = set(_.rstrip("/") for _ in get_norm_value(self.metadata, "conformsTo"))
            profiles.add(profile_id)
            self.metadata["conformsTo"] = [{"@id": _} for _ in sorted(profiles)]
        else:
            if profile_id not in self:
                profile_entity = self.add(ContextEntity(self, profile_id, properties={
                    "@type": ["CreativeWork", "Profile"],
                    "name": "Workflow RO-Crate",
                    "version": wroc_version,
                }))
                self.root_dataset.append_to("conformsTo", profile_entity)

    def add_workflow(
            self, source=None, dest_path=None, fetch_remote=False, validate_url=False, properties=None,
            main=False, lang="cwl", lang_version=None, gen_cwl=False, cls=ComputationalWorkflow,
            record_size=False
    ):
        workflow = self.add(cls(
            self, source=source, dest_path=dest_path, fetch_remote=fetch_remote,
            validate_url=validate_url, properties=properties, record_size=record_size
        ))
        if isinstance(lang, ComputerLanguage):
            assert lang.crate is self
            assert self.get(lang.id) is lang
        else:
            lang = get_lang(self, lang, version=lang_version)
            self.add(lang)
        lang_str = lang.id.rsplit("#", 1)[-1]
        workflow.lang = lang
        if main:
            self.mainEntity = workflow
            self._add_wroc_profile()
        if gen_cwl and lang_str != "cwl":
            if lang_str != "galaxy":
                raise ValueError(f"conversion from {lang.name} to abstract CWL not supported")
            cwl_source = galaxy_to_abstract_cwl(source)
            cwl_dest_path = Path(source).with_suffix(".cwl").name
            cwl_workflow = self.add_workflow(
                source=cwl_source, dest_path=cwl_dest_path, fetch_remote=fetch_remote, properties=properties,
                main=False, lang="cwl", gen_cwl=False, cls=WorkflowDescription, record_size=record_size
            )
            workflow.subjectOf = cwl_workflow
        return workflow

    def _add_wtroc_profile(self):
        wtroc_version = WTROC_VERSION_MAP.get(self.version)
        if wtroc_version is None:
            warnings.warn(f"RO-Crate version '{self.version}' is not compatible with Workflow Testing RO-Crate")
            wtroc_version = DEFAULT_WTROC_VERSION
        profile_id = f"{WTROC_PROFILE_BASE}/{wtroc_version}"
        if wtroc_version == "0.1":
            pass
        else:
            if profile_id not in self:
                profile_entity = self.add(ContextEntity(self, profile_id, properties={
                    "@type": ["CreativeWork", "Profile"],
                    "name": "Workflow Testing RO-Crate",
                    "version": wtroc_version,
                }))
                self.root_dataset.append_to("conformsTo", profile_entity)
        if WTROC_CONTEXT not in self.metadata.extra_contexts:
            self.metadata.extra_contexts.append(WTROC_CONTEXT)

    def add_test_suite(self, identifier=None, name=None, main_entity=None, properties=None):
        test_ref_prop = "mentions"
        if not main_entity:
            main_entity = self.mainEntity
            if not main_entity:
                test_ref_prop = "about"
        suite = self.add(TestSuite(self, identifier, properties=properties))
        if not properties or "name" not in properties:
            suite.name = name or suite.id.lstrip("#")
        if main_entity:
            suite["mainEntity"] = main_entity
        self.root_dataset.append_to(test_ref_prop, suite)
        self._add_wtroc_profile()
        return suite

    def add_test_instance(self, suite, url, resource="", service="jenkins", identifier=None, name=None, properties=None):
        suite = self.__validate_suite(suite)
        instance = self.add(TestInstance(self, identifier, properties=properties))
        instance.url = url
        instance.resource = resource
        if isinstance(service, TestService):
            assert service.crate is self
        else:
            service = get_service(self, service)
            self.add(service)
        instance.service = service
        if not properties or "name" not in properties:
            instance.name = name or instance.id.lstrip("#")
        suite.append_to("instance", instance)
        self._add_wtroc_profile()
        return instance

    def add_test_definition(
            self, suite, source=None, dest_path=None, fetch_remote=False, validate_url=False, properties=None,
            engine="planemo", engine_version=None, record_size=False
    ):
        suite = self.__validate_suite(suite)
        definition = self.add(
            TestDefinition(self, source=source, dest_path=dest_path, fetch_remote=fetch_remote,
                           validate_url=validate_url, properties=properties, record_size=record_size)
        )
        if isinstance(engine, SoftwareApplication):
            assert engine.crate is self
        else:
            engine = get_app(self, engine)
            self.add(engine)
        definition.engine = engine
        if engine_version is not None:
            definition.engineVersion = engine_version
        suite.definition = definition
        self._add_wtroc_profile()
        return definition

    def add_action(self, instrument, identifier=None, object=None, result=None, properties=None):
        if properties is None:
            properties = {}
        if "@type" not in properties:
            properties["@type"] = "CreateAction"
        action = self.add(ContextEntity(self, identifier, properties=properties))
        action["instrument"] = instrument
        if "name" not in properties:
            action.name = action.id.lstrip("#")
        if object:
            action["object"] = object
        if result:
            action["result"] = result
        return action

    def add_formal_parameter(
            self,
            name,
            additionalType,
            identifier=None,
            description=None,
            valueRequired=False,
            defaultValue=None,
            properties=None
    ):
        """\
        Add a FormalParameter to describe an input or output of a workflow.

        A FormalParameter represents an input or output slot of a workflow, not
        the actual value taken by a parameter. For further information see
        https://w3id.org/ro/wfrun/workflow

        Returns the created FormalParameter entity, which can be associated to
        a workflow (e.g. as an input) using the syntax:
          workflow_entity.append_to("input", formal_parameter_entity)
        """
        if properties is None:
            properties = {}
        props = {
            "@type": "FormalParameter",
            "name": name,
            "additionalType": additionalType,
            "valueRequired": valueRequired,
            "conformsTo": {
                "@id": "https://bioschemas.org/profiles/FormalParameter/1.0-RELEASE"
            }
        }
        if description:
            props["description"] = description
        if defaultValue:
            props["defaultValue"] = defaultValue
        props.update(properties)
        return self.add(
            ContextEntity(self, identifier=identifier, properties=props)
        )

    def add_jsonld(self, jsonld):
        """Add a JSON-LD dictionary as a contextual entity to the RO-Crate.

        The `@id` and `@type` keys must be present in the JSON-LD dictionary.

        Args:
            jsonld: A JSON-LD dictionary containing at least `@id` and `@type`.
        Return:
            The entity added to the RO-Crate.
        Raises:
            ValueError: if the jsonld object is empty or None or if the
                entity already exists (found via @id).
        """
        required_keys = {"@id", "@type"}
        if not jsonld or not required_keys.issubset(jsonld):
            raise ValueError("you must provide a non-empty JSON-LD dictionary with @id and @type set")
        entity_id = jsonld.pop("@id")
        if self.get(entity_id):
            raise ValueError(f"entity {entity_id} already exists in the RO-Crate")
        return self.add(ContextEntity(
            self,
            entity_id,
            properties=jsonld
        ))

    def update_jsonld(self, jsonld):
        """Update an entity in the RO-Crate from a JSON-LD dictionary.

        An `@id` must be present in the JSON-LD dictionary. Any other keys
        in the JSON-LD dictionary that start with `@` will be removed.

        Args:
            jsonld: A JSON-LD dictionary.
        Return:
            The updated entity.
        Raises:
            ValueError: if the jsonld object is empty or None, if @id was not
              provided, or if the entity was not found.
        """
        if not jsonld or "@id" not in jsonld:
            raise ValueError("you must provide a non-empty JSON-LD dictionary")
        entity_id = jsonld.pop("@id")
        entity: Entity = self.get(entity_id)
        if not entity:
            raise ValueError(f"entity {entity_id} does not exist in the RO-Crate")
        jsonld = {k: v for k, v in jsonld.items() if not k.startswith('@')}
        entity._jsonld.update(jsonld)
        return entity

    def add_or_update_jsonld(self, jsonld):
        """Add or update an entity from a JSON-LD dictionary.

        An `@id` must be present in the JSON-LD dictionary.

        Args:
            jsonld: A JSON-LD dictionary.
        Return:
            The added or updated entity.
        Raises:
            ValueError: if the jsonld object is empty or None or if @id was not
              provided.
        """
        if not jsonld or "@id" not in jsonld:
            raise ValueError("you must provide a non-empty JSON-LD dictionary")
        entity_id = jsonld.get("@id")
        entity: Entity = self.get(entity_id)
        if not entity:
            return self.add_jsonld(jsonld)
        return self.update_jsonld(jsonld)

    def __validate_suite(self, suite):
        if isinstance(suite, TestSuite):
            assert suite.crate is self
        else:
            suite = self.dereference(suite)
            if suite is None:
                raise ValueError("suite not found")
        return suite


class Subcrate(Dataset):

    def __init__(self, crate, source=None, dest_path=None, fetch_remote=False,
                 validate_url=False, properties=None, record_size=False):
        """
        Data-entity representing a subcrate inside another RO-Crate.

        :param crate: The parent crate
        :param source: The relative path to the subcrate, or its URL
        """
        super().__init__(crate, source, dest_path, fetch_remote,
                         validate_url, properties=properties, record_size=record_size)

        self._crate = None
        """
        A ROCrate instance allowing access to the nested RO-Crate.
        The nested RO-Crate is loaded on first access to any of its attribute.
        This attribute should not be confused with the crate attribute, which is a reference to the parent crate.
        Caller should rather use the get_crate() method to access the nested RO-Crate.
        """

    def _empty(self):
        return {
            "@id": self.id,
            "@type": "Dataset",
            "conformsTo": "https://w3id.org/ro/crate",
        }

    def get_crate(self) -> ROCrate:
        """
        Return the RO-Crate object referenced by this subcrate.
        """
        if self._crate is None:
            self._load_subcrate()

        return cast(ROCrate, self._crate)

    def _load_subcrate(self):
        """
        Load the nested RO-Crate from the source path or URL.
        """
        if self._crate is None:
            # load_subcrates=True to load further nested RO-Crate (on-demand / lazily too)
            if subject_of := self.get("subjectOf"):
                subcrate_uri = subject_of.id if isinstance(subject_of, Entity) else subject_of
                self._crate = ROCrate(subcrate_uri, load_subcrates=True)
            else:
                self._crate = ROCrate(self.source, load_subcrates=True)

    def write(self, base_path):
        super().write(base_path)
        if self.crate.mode == Mode.CREATE:
            self.get_crate().write(base_path / unquote(self.id))

    def stream(self, chunk_size=8192):
        yield from super().stream(chunk_size=chunk_size)
        if self.crate.mode == Mode.CREATE:
            for path, chunk in self.get_crate()._all_streams(chunk_size=chunk_size):
                yield os.path.join(unquote(self.id), path), chunk


def make_workflow_rocrate(workflow_path, wf_type, include_files=[],
                          fetch_remote=False, cwl=None, diagram=None,
                          version=DEFAULT_VERSION):
    wf_crate = ROCrate(version=version)
    workflow_path = Path(workflow_path)
    wf_crate.add_workflow(
        workflow_path, workflow_path.name, fetch_remote=fetch_remote,
        main=True, lang=wf_type, gen_cwl=(cwl is None)
    )
    for file_entry in include_files:
        wf_crate.add_file(file_entry)
    return wf_crate
