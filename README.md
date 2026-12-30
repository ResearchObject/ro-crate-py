[![Python package](https://github.com/ResearchObject/ro-crate-py/workflows/Python%20package/badge.svg)](https://github.com/ResearchObject/ro-crate-py/actions?query=workflow%3A%22Python+package%22) [![Upload Python Package](https://github.com/ResearchObject/ro-crate-py/workflows/Upload%20Python%20Package/badge.svg)](https://github.com/ResearchObject/ro-crate-py/actions?query=workflow%3A%22Upload+Python+Package%22) [![PyPI version](https://badge.fury.io/py/rocrate.svg)](https://pypi.org/project/rocrate/) [![DOI](https://zenodo.org/badge/216605684.svg)](https://zenodo.org/badge/latestdoi/216605684)

ro-crate-py is a Python library to create and consume [Research Object Crates](https://w3id.org/ro/crate). It supports the current [RO-Crate 1.3](https://w3id.org/ro/crate/1.3) specification as well as the older [RO-Crate 1.2](https://w3id.org/ro/crate/1.2), [RO-Crate 1.1](https://w3id.org/ro/crate/1.1) and [RO-Crate 1.0](https://w3id.org/ro/crate/1.0).

## Installation

ro-crate-py requires Python 3.11 or later. The easiest way to install is via [pip](https://docs.python.org/3/installing/):

```
pip install rocrate
```

To install the package with support for converting Galaxy workflows to CWL:

```
pip install rocrate[ga2cwl]
```

To install manually from this code base (e.g., to try the latest development revision):

```
git clone https://github.com/ResearchObject/ro-crate-py
cd ro-crate-py
pip install .
```

## Usage

### Creating an RO-Crate

In its simplest form, an RO-Crate is a directory tree with an `ro-crate-metadata.json` file at the top level. This file contains metadata about the other files and directories, represented by [data entities](https://www.researchobject.org/ro-crate/1.1/data-entities.html). These metadata consist both of properties of the data entities themselves and of other, non-digital entities called [contextual entities](https://www.researchobject.org/ro-crate/1.1/contextual-entities.html). A contextual entity can represent, for instance, a person, an organization or an event.

Suppose Alice and Bob worked on a research task together, which resulted in a manuscript written by both; additionally, Alice prepared a spreadsheet containing the experimental data, which Bob used to generate a diagram. We will create placeholder files for these documents:

```bash
mkdir exp
touch exp/paper.pdf
touch exp/results.csv
touch exp/diagram.svg
```

Let's make an RO-Crate to package all this:

```python
from rocrate.rocrate import ROCrate

crate = ROCrate()
paper = crate.add_file("exp/paper.pdf", properties={
    "name": "manuscript",
    "encodingFormat": "application/pdf"
})
table = crate.add_file("exp/results.csv", properties={
    "name": "experimental data",
    "encodingFormat": "text/csv"
})
diagram = crate.add_file("exp/diagram.svg", dest_path="images/figure.svg", properties={
    "name": "bar chart",
    "encodingFormat": "image/svg+xml"
})
```

The `dest_path` argument is used to specify the relative path of the file with respect to the crate's directory (which will be determined when the crate is written). Note that the first two `add_file` calls do not specify `dest_path`: in this case, it will be set to the source file's basename (`"paper.pdf"` in the first case), so the file will be at the crate's top level when it is written.

We've started by adding the data entities. Now we need contextual entities to represent Alice and Bob:

```python
from rocrate.model.person import Person

alice_id = "https://orcid.org/0000-0000-0000-0000"
bob_id = "https://orcid.org/0000-0000-0000-0001"
alice = crate.add(Person(crate, alice_id, properties={
    "name": "Alice Doe",
    "affiliation": "University of Flatland"
}))
bob = crate.add(Person(crate, bob_id, properties={
    "name": "Bob Doe",
    "affiliation": "University of Flatland"
}))
```

At this point, we have a representation of the various entities. Now we need to express the relationships between them. This is done by adding properties that reference other entities:

```python
paper["author"] = [alice, bob]
table["author"] = alice
diagram["author"] = bob
```

You can also add whole directories together with their contents. In an RO-Crate, a directory is represented by the `Dataset` entity. Create a directory with some placeholder files:

```bash
mkdir exp/logs
touch exp/logs/log1.txt
touch exp/logs/log2.txt
```

Now add it to the crate:

```python
logs = crate.add_dataset("exp/logs")
```

Finally, we serialize the crate to disk:

```python
crate.write("exp_crate")
```

Now the `exp_crate` directory should contain copies of all the files we added and an `ro-crate-metadata.json` file with a [JSON-LD](https://json-ld.org) representation of the entities and relationships we created, with the following layout:

```
exp_crate/
|-- images/
|   `-- figure.svg
|-- logs/
|   |-- log1.txt
|   `-- log2.txt
|-- paper.pdf
|-- results.csv
`-- ro-crate-metadata.json
```

Exploring the `exp_crate` directory, we see that all files and directories contained in `exp/logs` have been added recursively to the crate. However, in the `ro-crate-metadata.json` file, only the top level Dataset with `@id` `"exp/logs"` is listed. This is because we used `crate.add_dataset("exp/logs")` rather than adding every file individually. There is no requirement to represent every file and folder within the crate in the `ro-crate-metadata.json` file. If you do want to add files and directories recursively to the metadata, use `crate.add_tree` instead of `crate.add_dataset` (but note that it only works on local directory trees).

Some applications and services support RO-Crates stored as archives. To save the crate in zip format, use `write_zip`:

```python
crate.write_zip("exp_crate.zip")
```

#### Using an existing directory as the crate root

`add_dataset()` and its alias `add_directory()` use the destination path as the dataset's identifier. Reusing a destination replaces the previous entity. In a crate with the default root ID, `dest_path="."` resolves to `./` and replaces the root dataset in the written metadata. The original `crate.name` can still be visible before writing even though the exported root loses that value.

To make an ordinary directory the root of a new crate, initialize from that directory and then set the root metadata:

```python
from rocrate.rocrate import ROCrate

crate = ROCrate("exp", init=True)
crate.name = "Experiment results"
crate.description = "Files from the experiment"
crate.write_zip("experiment-root.zip")
```

To include several source directories, give each dataset a distinct destination. To place files from those directories together at the crate root, add them individually with distinct crate-relative paths.

#### Accessing and modifying the root data entity

The [root data entity](https://www.researchobject.org/ro-crate/specification/1.3/root-data-entity.html) represents the RO-Crate as a whole (with `@id` `"./"` by default) and is available as `crate.root_dataset`. For the most common crate-level metadata properties, `ROCrate` exposes convenience properties that read from and write directly to `crate.root_dataset`:

* `crate.name`
* `crate.description`
* `crate.datePublished` (initialized to the crate creation timestamp; accepts a `datetime` or ISO-8601 string and returns a `datetime`)
* `crate.license`
* `crate.creator`
* `crate.keywords`
* `crate.publisher`
* `crate.isBasedOn`
* `crate.image`
* `crate.creativeWorkStatus`
* `crate.mainEntity`

```python
crate.name = "Experimental results"
crate.description = "Manuscript, tabular data, and diagram from the experiment"
crate.license = "https://creativecommons.org/licenses/by/4.0/"
crate.creator = [alice, bob]
```

Because `crate.root_dataset` is a `Dataset` entity, you can use dictionary-style access or `append_to` on `crate.root_dataset` for any other Schema.org property (such as `author`, `citation`, or `funding`), and inspect its JSON-LD dictionary with `crate.root_dataset.properties()`:

```python
crate.root_dataset["author"] = [alice, bob]
crate.root_dataset.append_to("keywords", "ro-crate")
```

Setting a convenience property on `crate` (for example `crate.name = "..."`) is equivalent to setting the same key on `crate.root_dataset` (`crate.root_dataset["name"] = "..."`).

#### Appending elements to property values

What ro-crate-py entities actually store is their JSON representation:

```python
paper.properties()
```

```json
{
  "@id": "paper.pdf",
  "@type": "File",
  "name": "manuscript",
  "encodingFormat": "application/pdf",
  "author": [
    {"@id": "https://orcid.org/0000-0000-0000-0000"},
    {"@id": "https://orcid.org/0000-0000-0000-0001"},
  ]
}
```

When `paper["author"]` is accessed, a new list containing the `alice` and `bob` entities is generated on the fly. For this reason, calling `append` on `paper["author"]` won't actually modify the `paper` entity in any way. To add an author, use the `append_to` method instead:

```python
donald = crate.add(Person(crate, "https://en.wikipedia.org/wiki/Donald_Duck", properties={
  "name": "Donald Duck"
}))
paper.append_to("author", donald)
```

Note that `append_to` also works if the property to be updated is missing or has only one value:

```python
for n in "Mickey_Mouse", "Scrooge_McDuck":
    p = crate.add(Person(crate, f"https://en.wikipedia.org/wiki/{n}"))
    donald.append_to("follows", p)
```

#### Handling of special characters

Since RO-Crate entity identifiers are URIs (relative or absolute), special characters in them must be percent-encoded. When adding data entities from the local file system, this is handled automatically by the library:

```pycon
>>> crate = ROCrate()
>>> d = crate.add_dataset("read_crate/a b")
>>> d.id
'a%20b/'
>>> f = crate.add_file("read_crate/a b/c d.txt", dest_path="data/a b/c d.txt")
>>> f.id
'data/a%20b/c%20d.txt'
```

When adding an entity whose identifier is an absolute URI (see next section), on the other hand, the identifier provided by the user is expected to be a valid URI, in particular with any special characters in path components already percent-encoded.

#### Adding remote entities

Data entities can also be remote:

```python
input_data = crate.add_file("http://example.org/exp_data.zip")
```

By default the file won't be downloaded, and will be referenced by its URI in the serialized crate:

```json
{
  "@id": "http://example.org/exp_data.zip",
  "@type": "File"
},
```

If you add `fetch_remote=True` to the `add_file` call, however, the library (when `crate.write` is called) will try to download the file and include it in the output crate.

Another option that influences the behavior when dealing with remote entities is `validate_url`, also `False` by default: if it's set to `True`, when the crate is serialized, the library will try to open the URL to add / update metadata bits such as the content's length and format (but it won't try to download the file unless `fetch_remote` is also set).

#### Adding entities with an arbitrary type

An entity can be of any type listed in the [RO-Crate context](https://www.researchobject.org/ro-crate/1.1/context.jsonld). However, only a few of them have a counterpart (e.g., `File`) in the library's class hierarchy (either because they are very common or because they are associated with specific functionality that can be conveniently embedded in the class implementation). In other cases, you can explicitly pass the type via the `properties` argument:

```python
from rocrate.model.contextentity import ContextEntity

hackathon = crate.add(ContextEntity(crate, "#bh2021", properties={
    "@type": "Hackathon",
    "name": "Biohackathon 2021",
    "location": "Barcelona, Spain",
    "startDate": "2021-11-08",
    "endDate": "2021-11-12"
}))
```

Note that entities can have multiple types, e.g.:

```python
    "@type" = ["File", "SoftwareSourceCode"]
```

#### Selecting the RO-Crate specification version

By default, a newly created RO-Crate conforms to the [RO-Crate 1.3](https://w3id.org/ro/crate/1.3) specification, but 1.0, 1.1 and 1.2 are still supported:

```pycon
>>> from rocrate.rocrate import ROCrate
>>> crate = ROCrate()
>>> crate.version
'1.3'
>>> crate = ROCrate(version="1.0")
>>> crate.version
'1.0'
>>> crate.metadata.id
'ro-crate-metadata.jsonld'
```

When consuming an RO-Crate (see below), the `version` parameter is ignored, and the RO-Crate version is read from the metadata descriptor instead.


### Consuming an RO-Crate

An existing RO-Crate package can be loaded from a directory or zip file:

```python
crate = ROCrate('exp_crate')  # or ROCrate('exp_crate.zip')
for e in crate.get_entities():
    print(e.id, e.type)
```

```
./ Dataset
ro-crate-metadata.json CreativeWork
paper.pdf File
results.csv File
images/figure.svg File
https://orcid.org/0000-0000-0000-0000 Person
https://orcid.org/0000-0000-0000-0001 Person
```

The first two entities shown in the output are the [root data entity](https://www.researchobject.org/ro-crate/1.1/root-data-entity.html) and the [metadata file descriptor](https://www.researchobject.org/ro-crate/1.1/metadata.html), respectively. The former represents the whole crate, while the latter represents the metadata file. These are special entities managed by the `ROCrate` object, and are always present. The other entities are the ones we added in the [section on RO-Crate creation](#creating-an-ro-crate).

As shown above, `get_entities` allows to iterate over all entities in the crate. You can also access only data entities with `crate.data_entities` and only contextual entities with `crate.contextual_entities`. For instance:

```python
for e in crate.data_entities:
    author = e.get("author")
    if not author:
        continue
    elif isinstance(author, list):
        print(e.id, [p["name"] for p in author])
    else:
        print(e.id, repr(author["name"]))
```

```
paper.pdf ['Alice Doe', 'Bob Doe']
results.csv 'Alice Doe'
images/figure.svg 'Bob Doe'
```

You can fetch an entity by its `@id` as follows:

```python
article = crate.dereference("paper.pdf")
```

### Removing entities from crate metadata

Pass one or more entity objects or IDs to `crate.delete()`.

```python
from rocrate.model.contextentity import ContextEntity
from rocrate.rocrate import ROCrate

crate = ROCrate()
event = crate.add(ContextEntity(crate, "#example-event", properties={
    "@type": "Event",
    "name": "Example event",
}))
crate.delete(event)
assert crate.dereference("#example-event") is None
```

Deleting a data entity also removes it from the root dataset's `hasPart`.
Review references from other entities before deleting an entity they point to.
Remove or update those references separately. The root data entity and metadata
file descriptor are required and cannot be deleted.

Call `crate.write()` with an output directory to save the updated metadata.
Files already in the source or output directory remain on disk. When the crate
has a directory source, `write()` can copy unlisted source files even to a new
output directory. Check both the metadata and the written files when preparing
an export that should omit a payload.

## Advanced features

### Detached crates

[RO-Crate 1.2](https://www.researchobject.org/ro-crate/whats-changed-in-1-2) introduces the concept of _detached_ RO-Crates, which have no defined root directory: in detached crates, the metadata is accessed independently, for instance via an API or from a standalone metadata file. By contrast, "traditional" crates that describe a payload of files and directories contained in a root directory are called _attached_.

Both detached and attached crates can have a root data entity with an absolute URI as `@id`. To create an RO-Crate whose root data entity `@id` is different from the default `./`, use the `root_dataset_id` argument in the constructor:

```python
from rocrate.rocrate import ROCrate

url = "http://example.com/crate/"
crate = ROCrate(root_dataset_id=url)
```

In detached crates, _all_ data entities must be web-based, i.e., have an absolute URI as `@id`:

```python
file_1 = crate.add_file(f"{url}file_1")  # http://example.com/crate/file_1
```

The [recommended way](https://www.researchobject.org/ro-crate/specification/1.3/structure.html#types-of-ro-crate) to store a detached crate on disk is to write a single metadata file called `${prefix}-ro-crate-metadata.json`, where `${prefix}` is a variable. The library supports this through the `write_detached` method, which takes as argument an arbitrary path (a warning will be issued if the path does not follow the above pattern):

```python
crate.write_detached("/tmp/example-ro-crate-metadata.json")
```

One of the ways to consume a detached crate is to read the metadata from a local file. For instance, to read the crate that we just wrote:

```python
read_crate = ROCrate("/tmp/example-ro-crate-metadata.json")
read_file_1 = read_crate.dereference(f"{url}file_1")
```

This also works with a local `file://` URI:

```python
read_crate = ROCrate("file:///tmp/example-ro-crate-metadata.json")
```

and with a remote URI:

```python
base = "https://raw.githubusercontent.com/ResearchObject/ro-crate-py/master/test/test-data/"
read_crate = ROCrate(f"{base}detached-ro-crate-metadata.json")
assert read_crate.root_dataset.id == base
sample_file = read_crate.dereference(f"{base}sample_file.txt")
test_file_galaxy = read_crate.dereference(f"{base}test_file_galaxy.txt")
```

Another way to read a detached crate is to pass a JSON dictionary with the RO-Crate metadata directly to `ROCrate`. For instance:

```python
import json
from rocrate.rocrate import ROCrate

with open("/tmp/example-ro-crate-metadata.json") as f:
    metadata = json.load(f)
crate = ROCrate(metadata)
```

In the above example we read the metadata from a local file, but you could get it from an API endpoint or any other source.


### Subcrates

An RO-Crate can contain one or more nested RO-Crates. For instance, consider the following layout:

```
crate_with_subcrates/
|-- file.txt
|-- ro-crate-metadata.json
|-- subcrate
|   |-- ro-crate-metadata.json
|   |-- subfile.txt
|   `-- subsubcrate
|       |-- deepfile.txt
|       `-- ro-crate-metadata.json
`-- subcrate2
    |-- ro-crate-metadata.json
    `-- subfile.txt
```

In the JSON-LD metadata, the presence of a nested crate rooted at a given directory is indicated by a `conformsTo` pointing to the generic RO-Crate profile `https://w3id.org/ro/crate` (see [Referencing other RO-Crates](https://www.researchobject.org/ro-crate/specification/1.3/data-entities.html#referencing-other-ro-crates)):

```json
{
    "@id": "subcrate/",
    "@type": "Dataset",
    "conformsTo": "https://w3id.org/ro/crate"
}
```

Since nested crates can potentially contain many and / or large files, they are not loaded by default: to enable their loading, pass `load_subcrates=True` to the `RO-Crate` initializer:

```pycon
>>> from rocrate.rocrate import ROCrate
>>> crate = ROCrate("test/test-data/crate_with_subcrates", load_subcrates=True)
>>> crate.subcrate_entities
[<subcrate/ Dataset>, <subcrate2/ Dataset>]
```

At this point, the nested crates have not been loaded yet. You can load a nested crate explicitly:

```pycon
>>> nested_crate = subcrate.get_crate()
>>> nested_crate.data_entities
[<subfile.txt File>, <subsubcrate/ Dataset>]
>>> nested_crate.subcrate_entities
[<subsubcrate/ Dataset>]
```

Alternatively, you can dereference an item from the higher level crate:

```pycon
>>> crate.dereference("subcrate2/subfile.txt")
<subfile.txt File>
```

Up to this point, we have seen how to consume an existing RO-Crate. The following example shows how to create a new one:

```pycon
>>> crate = ROCrate()
>>> crate.add_file("test/test-data/test_file_galaxy.txt")
<test_file_galaxy.txt File>
>>> subcrate = crate.add_subcrate(dest_path="subcrate/")
>>> subcrate
<subcrate/ Dataset>
>>> assert subcrate.get("conformsTo") == "https://w3id.org/ro/crate"
>>> assert crate.subcrate_entities == [subcrate]
>>> subcrate_crate = subcrate.get_crate()
>>> subcrate_crate
<rocrate.rocrate.ROCrate object at 0x7e4b79adfad0>
>>> subsubcrate = subcrate_crate.add_subcrate(dest_path="subsubcrate/")
>>> assert subcrate_crate.subcrate_entities == [subsubcrate]
>>> subsubcrate_crate = subsubcrate.get_crate()
>>> subsubf = subsubcrate_crate.add_file("setup.cfg")
>>> assert crate.dereference("subcrate/subsubcrate/setup.cfg") is subsubf
>>> crate.write("/tmp/crate_with_subcrates")
```

### Modifying the crate from JSON-LD dictionaries

The `add_jsonld` method allows to add a contextual entity directly from a
JSON-LD dictionary containing at least the `@id` and `@type` keys:

```python
crate.add_jsonld({
    "@id": "https://orcid.org/0000-0000-0000-0000",
    "@type": "Person",
    "name": "Alice Doe"
})
```

Existing entities can be updated from JSON-LD dictionaries via `update_jsonld`:

```python
crate.update_jsonld({
    "@id": "https://orcid.org/0000-0000-0000-0000",
    "name": "Alice K. Doe"
})
```

There is also an `add_or_update_jsonld` method that adds the entity if it's
not already in the crate and updates it if it already exists (note that, when
updating, the `@type` key is ignored). This allows to "patch" an RO-Crate from
a JSON-LD file. For instance, suppose you have the following `patch.json` file:

```json
{
    "@graph": [
        {
            "@id": "./",
            "author": {"@id": "https://orcid.org/0000-0000-0000-0001"}
        },
        {
            "@id": "https://orcid.org/0000-0000-0000-0001",
            "@type": "Person",
            "name": "Bob Doe"
        }
    ]
}
```

Then the following sets Bob as the author of the crate according to the above
file:

```python
crate = ROCrate("temp-crate")
with open("patch.json") as f:
    json_data = json.load(f)
for d in json_data.get("@graph", []):
    crate.add_or_update_jsonld(d)
```

### Adding workflows and workflow testing metadata

In addition to the `rocrate add workflow` and `rocrate add test-*` CLI subcommands, `ROCrate` provides Python methods to register computational workflows and [workflow testing metadata](https://crs4.github.io/life_monitor/workflow_testing_ro_crate).

#### Adding a workflow with `add_workflow`

`ROCrate.add_workflow` registers a workflow file as a `ComputationalWorkflow` entity (`@type`: `["File", "SoftwareSourceCode", "ComputationalWorkflow"]`) and associates it with a `ComputerLanguage` entity via `programmingLanguage`:

* `source` / `dest_path`: local path or URI of the workflow file and its destination path inside the crate (along with standard file options `fetch_remote`, `validate_url`, `properties`, and `record_size`).
* `main`: when `True` (default `False`), sets `crate.mainEntity` to the workflow and adds the [Workflow RO-Crate](https://w3id.org/workflowhub/workflow-ro-crate/1.0) profile to `conformsTo`.
* `lang`: workflow language identifier (default `"cwl"`; built-in names are `"cwl"`, `"galaxy"`, `"knime"`, `"nextflow"`, `"snakemake"`, `"compss"`, and `"autosubmit"`, case-insensitive) or an existing `ComputerLanguage` entity already added to the crate.
* `lang_version`: optional language version string attached to the built-in `ComputerLanguage` entity.
* `gen_cwl`: when `True` (default `False`) for a Galaxy workflow (requires `pip install rocrate[ga2cwl]`), generates an abstract CWL `WorkflowDescription` and links it via `subjectOf`.
* `cls`: entity class to instantiate (default `ComputationalWorkflow`).

#### Adding test suites, instances, and definitions with `add_test_*`

To describe automated workflow tests following the [Workflow Testing RO-Crate](https://crs4.github.io/life_monitor/workflow_testing_ro_crate) profile (automatically adding the profile and extra JSON-LD context to the crate), use:

* `crate.add_test_suite(identifier=None, name=None, main_entity=None, properties=None)`: creates a `TestSuite` entity. If `main_entity` is omitted, it defaults to `crate.mainEntity`; when a main entity is present, the suite is linked from `crate.root_dataset` via `mentions` (otherwise via `about`). Registered suites can be retrieved with `crate.test_suites`.
* `crate.add_test_instance(suite, url, resource="", service="jenkins", identifier=None, name=None, properties=None)`: creates a `TestInstance` linked to `suite` (a `TestSuite` object or its `@id`). `service` accepts a built-in name (`"jenkins"`, `"travis"`, or `"github"`, case-insensitive) or a `TestService` entity already added to the crate.
* `crate.add_test_definition(suite, source=None, dest_path=None, fetch_remote=False, validate_url=False, properties=None, engine="planemo", engine_version=None, record_size=False)`: registers a `TestDefinition` file on `suite`. `engine` accepts `"planemo"` or a `SoftwareApplication` entity already added to the crate, with an optional `engine_version` string.

For example, the following creates a Workflow RO-Crate with workflow testing metadata (corresponding to the CLI example below):

```python
from rocrate.rocrate import ROCrate

crate = ROCrate()
wf = crate.add_workflow(
    "test/test-data/ro-crate-galaxy-sortchangecase/sort-and-change-case.ga",
    dest_path="sort-and-change-case.ga",
    main=True,
    lang="galaxy",
)
suite = crate.add_test_suite(identifier="#test1", name="test1")
instance = crate.add_test_instance(
    suite,
    "http://example.org/jenkins",
    resource="job/tests/",
    service="jenkins",
    identifier="#test1_1",
)
definition = crate.add_test_definition(
    suite,
    source="test/test-data/ro-crate-galaxy-sortchangecase/test/test1/sort-and-change-case-test.yml",
    dest_path="test/test1/sort-and-change-case-test.yml",
    engine="planemo",
    engine_version=">=0.70",
)
assert crate.mainEntity is wf
assert suite in crate.test_suites
```

## Command Line Interface

`ro-crate-py` includes a hierarchical command line interface: the `rocrate` tool. `rocrate` is the top-level command, while specific functionalities are provided via sub-commands. Currently, the tool allows to initialize a directory tree as an RO-Crate (`rocrate init`) and to modify the metadata of an existing RO-Crate (`rocrate add`).

```console
$ rocrate --help
Usage: rocrate [OPTIONS] COMMAND [ARGS]...

Options:
  --help  Show this message and exit.

Commands:
  add
  init
  write-zip
```

### Crate initialization

The `rocrate init` command explores a directory tree and generates an RO-Crate metadata file (`ro-crate-metadata.json`) listing all files and directories as `File` and `Dataset` entities, respectively.

```console
$ rocrate init --help
Usage: rocrate init [OPTIONS]

Options:
  --gen-preview         Generate a HTML preview file for the crate.
  -e, --exclude NAME    Exclude files or directories from the metadata file.
                        NAME may be a single name or a comma-separated list of
                        names.
  -c, --crate-dir PATH  The path to the root data entity of the crate.
                        Defaults to the current working directory.
  --help                Show this message and exit.
```

The command acts on the current directory, unless the `-c` option is specified. The metadata file is added (overwritten if present) to the directory at the top level, turning it into an RO-Crate.

### Adding items to the crate

The `rocrate add` command allows to add file, datasets (directories), workflows and other entity types (currently [testing-related metadata](https://crs4.github.io/life_monitor/workflow_testing_ro_crate)) to an RO-Crate:

```console
$ rocrate add --help
Usage: rocrate add [OPTIONS] COMMAND [ARGS]...

Options:
  --help  Show this message and exit.

Commands:
  dataset
  file
  test-definition
  test-instance
  test-suite
  workflow
```

Note that data entities (e.g., workflows) must already be present in the directory tree: the effect of the command is to register them in the metadata file.

### Example

```bash
# From the ro-crate-py repository root
cd test/test-data/ro-crate-galaxy-sortchangecase
```

This directory is already an RO-Crate. Delete the metadata file to get a plain directory tree:

```bash
rm ro-crate-metadata.json
```

Now the directory tree contains several files and directories, including a Galaxy workflow and a Planemo test file, but it's not an RO-Crate since there is no metadata file. Initialize the crate:

```bash
rocrate init
```

This creates an `ro-crate-metadata.json` file that lists files and directories rooted at the current directory. Note that the Galaxy workflow is listed as a plain `File`:

```json
{
  "@id": "sort-and-change-case.ga",
  "@type": "File"
}
```

To register the workflow as a `ComputationalWorkflow`:

```bash
rocrate add workflow -l galaxy sort-and-change-case.ga
```

Now the workflow has a type of `["File", "SoftwareSourceCode", "ComputationalWorkflow"]` and points to a `ComputerLanguage` entity that represents the Galaxy workflow language. Also, the workflow is listed as the crate's `mainEntity` (this is required by the [Workflow RO-Crate profile](https://w3id.org/workflowhub/workflow-ro-crate/1.0), a subtype of RO-Crate which provides extra specifications for workflow metadata).

To add [workflow testing metadata](https://crs4.github.io/life_monitor/workflow_testing_ro_crate) to the crate:

```bash
rocrate add test-suite -i '#test1'
rocrate add test-instance '#test1' http://example.com -r jobs -i '#test1_1'
rocrate add test-definition '#test1' test/test1/sort-and-change-case-test.yml -e planemo -v '>=0.70'
```

To add files or directories after crate initialization:

```bash
cp ../sample_file.txt .
rocrate add file sample_file.txt -P name=sample -P description="Sample file"
cp -r ../test_add_dir .
rocrate add dataset test_add_dir
```

The above example also shows how to set arbitrary properties for the entity with `-P`. This is supported by most `rocrate add` subcommands.

```console
$ rocrate add workflow --help
Usage: rocrate add workflow [OPTIONS] PATH

Options:
  -l, --language [cwl|galaxy|knime|nextflow|snakemake|compss|autosubmit]
                                  The workflow language.
  -c, --crate-dir PATH            The path to the root data entity of the
                                  crate. Defaults to the current working
                                  directory.
  -P, --property KEY=VALUE        Add an additional property to the metadata
                                  for this entity. Can be used multiple times
                                  to set multiple properties.
  --help                          Show this message and exit.
```

## License

* Copyright 2019-2026 The University of Manchester, UK
* Copyright 2020-2026 Vlaams Instituut voor Biotechnologie (VIB), BE
* Copyright 2020-2026 Barcelona Supercomputing Center (BSC), ES
* Copyright 2020-2026 Center for Advanced Studies, Research and Development in Sardinia (CRS4), IT
* Copyright 2022-2026 École Polytechnique Fédérale de Lausanne, CH
* Copyright 2024-2026 Data Centre, SciLifeLab, SE
* Copyright 2024-2026 National Institute of Informatics (NII), JP
* Copyright 2025-2026 Senckenberg Society for Nature Research (SGN), DE
* Copyright 2025-2026 European Molecular Biology Laboratory (EMBL), Heidelberg, DE
* Copyright 2026 Spanish National Research Council (CSIC), ES
* Copyright 2026 Helmholtz-Zentrum Dresden-Rossendorf (HZDR), DE

Licensed under the
Apache License, version 2.0 <https://www.apache.org/licenses/LICENSE-2.0>,
see the file `LICENSE.txt` for details.

## Cite as

[![DOI](https://zenodo.org/badge/216605684.svg)](https://zenodo.org/badge/latestdoi/216605684)

The above DOI corresponds to the latest versioned release as [published to Zenodo](https://zenodo.org/record/3956493), where you will find all earlier releases.
To cite `ro-crate-py` independent of version, use <https://doi.org/10.5281/zenodo.3956493>, which will always redirect to the latest release.

You may also be interested in the paper [Packaging research artefacts with RO-Crate](https://doi.org/10.3233/DS-210053).
