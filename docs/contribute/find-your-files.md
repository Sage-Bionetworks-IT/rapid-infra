# Finding your files

Each registered file is a Synapse file in your bucket's project, at the same path as its key in the bucket. The Synapse file points at the object in the bucket, and nothing is copied. Opening anything in the project needs [`view`][view] on it, and downloading a file's content needs [`download`][download] or a higher level, in the project's [`project_acl`][project_acl].

| What | Where in the project | Name |
|---|---|---|
| A registered file | Its path in the bucket | Its file name |
| The batch's [report][report] | The [`intake-reports`][intake-reports] folder | [`intake-report <sourceId> <batchId>`][report] |

## Open one file { #open-one-file }

Open the folders of the file's path in the project: the bucket's `example-source-dev/batch-01/fhir/Patient.ndjson` is the project's `example-source-dev/batch-01/fhir/Patient.ndjson`. The file's annotations come from its sidecar entry and from the run. [FileAnnotations][fileannotations] lists every key, and [Annotations](../how-it-works/synapse.md#annotations) says where each one comes from.

**Example:** the worked example's `example-source-dev/first-batch-01/registry/visits.csv` ([Sending a batch](send-a-batch.md)) has these annotations, among others:

| Annotation | Value |
|---|---|
| [`rddcClass`][rddcclass] | `TabularFile` |
| [`modality`][modality] | `clinical_tabular` |
| [`recordCount`][recordcount] | `3` |
| [`synthetic`][synthetic] | `true` |
| [`batchId`][batchid] | `first-batch-01` |
| [`submittedBy`][submittedby] | your Synapse user ID |

## See a whole batch in one table { #see-a-whole-batch-in-one-table }

Open the batch's [report][report], [`intake-report <sourceId> <batchId>`][report], in the project's [`intake-reports`][intake-reports] folder. Opening it takes [`download`][download] on it. It has a row for each file of the batch, and a column for each annotation key that the files get from their sidecar entries ([The report](after-the-run.md#the-report)).

[batchid]: ../reference/schemas.md#fileannotations.batchid
[download]: ../reference/schemas.md#acl.download
[fileannotations]: ../reference/schemas.md#fileannotations
[intake-reports]: ../reference/glossary.md#intake-reports-folder
[modality]: ../reference/schemas.md#fileannotations.modality
[project_acl]: ../reference/schemas.md#project.project_acl
[rddcclass]: ../reference/schemas.md#fileannotations.rddcclass
[recordcount]: ../reference/schemas.md#fileannotations.recordcount
[report]: ../reference/glossary.md#report
[submittedby]: ../reference/schemas.md#fileannotations.submittedby
[synthetic]: ../reference/schemas.md#fileannotations.synthetic
[view]: ../reference/schemas.md#acl.view
