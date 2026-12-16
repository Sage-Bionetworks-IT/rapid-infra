---
hide:
  - navigation
  - toc
---

# RAPID intake

RAPID intake registers the data that providers upload to Amazon S3 as Synapse files that point at the S3 objects, so no data is copied.
A contributor uploads a [batch](reference/glossary.md#batch)'s files to the provider's bucket, then submits its [RDDC sidecar](https://sage-bionetworks.github.io/rddc-model/sidecar-overview.html), which lists them, to the project's [Upload Task](reference/glossary.md#upload-task) in Synapse.
Synapse invokes the `rapid-intake` [executor](reference/glossary.md#executor) for the [run](reference/glossary.md#run), and the executor acts for the bucket's data manager on that run only: it checks the batch, registers each file that passes, and reports the outcome.

[How do I send a batch?](contribute/index.md){ .md-button .md-button--primary }
[Why was my batch rejected?](contribute/checks.md){ .md-button }
[Who can read the data?](how-it-works/access.md){ .md-button }
[How do I add a provider?](develop/add-a-provider.md){ .md-button }

## One batch, from bucket to Synapse

```text title="In the provider's bucket, uploaded with STS credentials from the sts folder"
s3://rapid-local-provider/example-source-local/local-08/
├── docs/README.txt
├── fhir/Patient.ndjson
└── registry/visits.csv
```

```text title="In Synapse, after the submission of the batch's _sidecar.json"
submissions/_sidecar.json                      version 5: the sidecar that run 118 read
run 118 of the Upload Task                     COMPLETED SUCCEEDED, as user 3412393, submitted by 3412394
data/example-source-local/local-08/registry/visits.csv
    a Synapse file that points at the S3 object
    rddcClass TabularFile · modality clinical_tabular · recordCount 3
    sourceId example-source-local · batchId local-08 · submittedBy 3412394
intake-reports/intake-report example-source-local local-08
    the batch's report: one row per file, each REGISTERED
```

This is the worked example of [Sending a batch](contribute/send-a-batch.md), on the [local stack](develop/local.md).
The sidecar names the CSV a [`rddc:TabularFile`](https://sage-bionetworks.github.io/rddc-model/data-classes.html#tabularfile), and that class sets its [`modality`](reference/schemas.md#fileannotations.modality).
The run adds the batch's [`sourceId`](reference/schemas.md#fileannotations.sourceid) and [`batchId`](reference/schemas.md#fileannotations.batchid), and the Synapse user who submitted the sidecar as [`submittedBy`](reference/schemas.md#fileannotations.submittedby).
The run then messages the project's [`notify`](reference/schemas.md#project.notify) lists with a link to the [report](contribute/after-the-run.md#the-report).

## Find your path

<div class="grid cards" markdown>

-   **Contribute data**

    ---

    For contributors: send a batch and act on its report.

    - [Before you start](contribute/index.md)
    - [Sending a batch](contribute/send-a-batch.md)
    - [After the run](contribute/after-the-run.md)
    - [What rejects a batch](contribute/checks.md)

-   **How it works**

    ---

    For evaluators: a run's stages, storage and access, and what Synapse gets.

    - [A run, step by step](how-it-works/run.md)
    - [Storage and access](how-it-works/access.md)
    - [What Synapse gets](how-it-works/synapse.md)

-   **Develop**

    ---

    Give a provider a bucket and a Synapse project, change the configuration, deploy, and run it all locally.

    - [Adding a provider](develop/add-a-provider.md)
    - [Changing the configuration](develop/change-config.md)
    - [Deploying](develop/deploy.md)
    - [Running the local stack](develop/local.md)

-   **Reference**

    ---

    Every key of the two config files, and every record a run writes.

    - [`config/aws/{env}.yaml`](reference/schemas.md#awsconfig)
    - [`config/synapse/{env}.yaml`](reference/schemas.md#synapsetemplate)
    - [Glossary](reference/glossary.md)

-   **The RDDC data model**

    ---

    The sidecar format and the data classes, which RAPID intake reads but does not define.

    - [Sidecar overview](https://sage-bionetworks.github.io/rddc-model/sidecar-overview.html)
    - [Sidecar tutorial](https://sage-bionetworks.github.io/rddc-model/tutorial.html)
    - [Choosing a class](https://sage-bionetworks.github.io/rddc-model/data-overview.html#choosing-a-class)

</div>
