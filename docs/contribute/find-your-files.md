# Finding your files

Each registered file is a Synapse file in your project's `data` folder, at the same path as its key in the bucket.
The Synapse file points at the object in the bucket, and nothing is copied.
Opening anything in the project needs [`view`][view] on it, and downloading a file's content needs [`download`][download] or a higher level, in the project's [`project_acl`][project_acl].

| What | Where in the project | Name |
|---|---|---|
| A registered file | The `data` folder, then its key in the bucket | Its file name |
| The batch's [report][report] | The [`intake-reports`][intake-reports] folder | [`intake-report <sourceId> <batchId>`][report] |
| The batch's sidecar | The [`submissions`][submissions] folder, one version per submission | The sidecar's file name |

## Open one file { #open-one-file }

Open the `data` folder, then the folders of the file's key: the bucket's `example-source-local/local-08/registry/visits.csv` is the project's `data/example-source-local/local-08/registry/visits.csv`.
The file's annotations come from its sidecar entry and from the run.
[FileAnnotations][fileannotations] lists every key, and [Annotations](../how-it-works/synapse.md#annotations) says where each one comes from.

**Example:** the worked example's three files ([Sending a batch](send-a-batch.md)), in the folder `data/example-source-local/local-08/` (`syn9603185`):

| File | Synapse file | [`rddcClass`][rddcclass] | [`modality`][modality] | [`recordCount`][recordcount] |
|---|---|---|---|---|
| `docs/README.txt` | `syn9603190` | `DocumentationFile` | `metadata` | |
| `fhir/Patient.ndjson` | `syn9603191` | `FhirNdjsonFile` | `clinical_fhir` | `30` |
| `registry/visits.csv` | `syn9603192` | `TabularFile` | `clinical_tabular` | `3` |

Every one of them also has these annotations:

| Annotation | Value |
|---|---|
| [`sourceId`][sourceid] | `example-source-local` |
| [`batchId`][batchid] | `local-08` |
| [`contributorId`][contributorid] | `example-contributor-local` |
| [`submittedBy`][submittedby] | `3412394`, the contributor who submitted the sidecar |
| [`sidecarId`][sidecarid] | `urn:uuid:ec5beab0-1028-4ad4-a901-0c9f5baf7675` |
| [`synthetic`][synthetic] | `true` |

Each file's current version is linked to the run's [provenance activity][provenance-activity], `intake example-source-local local-08`, which used the submitted sidecar, version 5 of `syn9602628` ([Provenance](../how-it-works/synapse.md#provenance)).

## See a whole batch in one table { #see-a-whole-batch-in-one-table }

Open the batch's [report][report], [`intake-report <sourceId> <batchId>`][report], in the project's [`intake-reports`][intake-reports] folder.
Opening it takes [`download`][download] on it.
It has a row for each file of the batch, and a column for each annotation key that the files get from their sidecar entries ([The report](after-the-run.md#the-report)).

[batchid]: ../reference/schemas.md#fileannotations.batchid
[contributorid]: ../reference/schemas.md#fileannotations.contributorid
[download]: ../reference/schemas.md#acl.download
[fileannotations]: ../reference/schemas.md#fileannotations
[intake-reports]: ../reference/glossary.md#intake-reports-folder
[modality]: ../reference/schemas.md#fileannotations.modality
[project_acl]: ../reference/schemas.md#project.project_acl
[provenance-activity]: ../reference/glossary.md#provenance-activity
[rddcclass]: ../reference/schemas.md#fileannotations.rddcclass
[recordcount]: ../reference/schemas.md#fileannotations.recordcount
[report]: ../reference/glossary.md#report
[sidecarid]: ../reference/schemas.md#fileannotations.sidecarid
[sourceid]: ../reference/schemas.md#fileannotations.sourceid
[submissions]: ../reference/glossary.md#submissions-folder
[submittedby]: ../reference/schemas.md#fileannotations.submittedby
[synthetic]: ../reference/schemas.md#fileannotations.synthetic
[view]: ../reference/schemas.md#acl.view
