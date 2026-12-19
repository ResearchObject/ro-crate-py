#!/usr/bin/env python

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

from pathlib import Path
import requests
import shutil
import urllib.request
import warnings
from io import BytesIO, StringIO
from urllib.parse import unquote

from .file_or_dir import FileOrDir
from ..utils import is_url, iso_now


class File(FileOrDir):

    def _empty(self):
        val = {
            "@id": self.id,
            "@type": 'File'
        }
        return val

    def _has_writeable_stream(self):
        if isinstance(self.source, (BytesIO, StringIO)):
            return True
        elif is_url(str(self.source)):
            return self.fetch_remote
        else:
            return self.source is not None

    def _write_from_stream(self, out_file_path):
        if not self._has_writeable_stream():
            # is this does not correspond to a writeable stream (i.e. it is a url but fetch_remote is False),
            # we still want to consume the stream to consume file headers, run the size calculation, etc.
            all(self.stream())
            return None

        out_file_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_file_path, 'wb') as out_file:
            for _, chunk in self.stream():
                out_file.write(chunk)
        return out_file_path

    def _copy_file(self, path, out_file_path):
        out_file_path.parent.mkdir(parents=True, exist_ok=True)
        copied = False
        if not out_file_path.exists() or not out_file_path.samefile(path):
            shutil.copy(path, out_file_path)
            copied = True
        if self.record_size:
            self._jsonld['contentSize'] = str(out_file_path.stat().st_size)
        # only report files actually written by this call: a file that is
        # already at the destination (e.g. because the output directory is
        # also the source directory) was not written by the crate
        return out_file_path if copied else None

    def write(self, base_path):
        if self.fetch_remote and is_url(str(self.source)):
            if is_url(self.id):
                relative_dest_uri = self.get("localPath") or self.id
            else:
                relative_dest_uri = self.id
            if is_url(relative_dest_uri):
                if relative_dest_uri.startswith(self.crate.root_dataset.id):
                    relative_dest_uri = relative_dest_uri[len(self.crate.root_dataset.id):]
                else:
                    relative_dest_uri = relative_dest_uri.rsplit("/", 1)[-1]
        else:
            relative_dest_uri = self.id
        out_file_path = Path(base_path) / unquote(relative_dest_uri)
        if isinstance(self.source, (BytesIO, StringIO)) or is_url(str(self.source)):
            return self._write_from_stream(out_file_path)
        elif self.source is None:
            # Allows to record a File entity whose @id does not exist, see #73
            warnings.warn(f"No source for {self.id}")
            return None
        else:
            return self._copy_file(self.source, out_file_path)

    def _stream_from_stream(self, stream):
        size = 0
        read = stream.read()
        if isinstance(self.source, StringIO):
            read = read.encode('utf-8')
        while len(read) > 0:
            yield unquote(self.id), read
            size += len(read)
            read = stream.read()
            if isinstance(self.source, StringIO):
                read = read.encode('utf-8')

        if self.record_size:
            self._jsonld['contentSize'] = str(size)

    def _stream_from_url(self, url, chunk_size=8192):
        if self.fetch_remote or self.validate_url:
            if self.validate_url:
                if url.startswith("http"):
                    with requests.head(url) as response:
                        self._jsonld.update({
                            'contentSize': response.headers.get('Content-Length'),
                            'encodingFormat': response.headers.get('Content-Type')
                        })
                    if not self.fetch_remote:
                        date_published = response.headers.get("Last-Modified", iso_now())
                        self._jsonld['sdDatePublished'] = date_published
            if self.fetch_remote:
                size = 0
                self._jsonld['contentUrl'] = str(url)
                with urllib.request.urlopen(url) as response:
                    while chunk := response.read(chunk_size):
                        yield unquote(self.id), chunk
                        size += len(chunk)

                # yield once for an empty file
                if size == 0:
                    yield unquote(self.id), b""

                if self.record_size:
                    self._jsonld['contentSize'] = str(size)

    def _stream_from_file(self, path, chunk_size=8192):
        size = 0
        with open(path, 'rb') as f:
            while chunk := f.read(chunk_size):
                yield unquote(self.id), chunk
                size += len(chunk)

        # yield once for an empty file
        if size == 0:
            yield unquote(self.id), b""

        if self.record_size:
            self._jsonld['contentSize'] = str(size)

    def stream(self, chunk_size=8192):
        if isinstance(self.source, (BytesIO, StringIO)):
            yield from self._stream_from_stream(self.source)
        elif is_url(str(self.source)):
            yield from self._stream_from_url(self.source, chunk_size)
        elif self.source is None:
            # Allows to record a File entity whose @id does not exist, see #73
            warnings.warn(f"No source for {self.id}")
        else:
            yield from self._stream_from_file(self.source, chunk_size)
