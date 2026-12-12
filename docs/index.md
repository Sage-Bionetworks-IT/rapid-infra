---
hide:
  - navigation
  - toc
---

# RAPID intake

RAPID intake registers the data that providers upload to Amazon S3 as Synapse files that point at the S3 objects, so no data is copied. A provider uploads a [batch](reference/glossary.md#batch): a folder of files and an [RDDC sidecar](https://sage-bionetworks.github.io/rddc-model/sidecar-overview.html) that lists them. The sidecar's arrival starts a [run](reference/glossary.md#run), which checks the batch, registers each file that passes and reports the outcome.

[How do I send a batch?](contribute/index.md){ .md-button .md-button--primary }
[Why was my batch rejected?](contribute/checks.md){ .md-button }
[Who can read the data?](how-it-works/access.md){ .md-button }
[How do I add a provider?](develop/add-a-provider.md){ .md-button }

## One batch, from bucket to Synapse

```text title="In the provider's bucket"
s3://rapid-dev-provider-example/example-source-dev/first-batch-01/
├── registry/visits.csv     uploaded first
└── _sidecar.json           uploaded last, which starts the run
```

```text title="In the provider's Synapse project, after the run"
example-source-dev/first-batch-01/registry/visits.csv
    a Synapse file that points at the S3 object
    rddcClass TabularFile · modality clinical_tabular · recordCount 3
    sourceId example-source-dev · batchId first-batch-01 · submittedBy <the uploader>
intake-reports/intake-report example-source-dev first-batch-01
    the batch's report: one row per file, with its status
```

The sidecar names the CSV a [`rddc:TabularFile`](https://sage-bionetworks.github.io/rddc-model/data-classes.html#tabularfile), and that class sets its [`modality`](reference/schemas.md#fileannotations.modality). The run adds the batch's [`sourceId`](reference/schemas.md#fileannotations.sourceid) and [`batchId`](reference/schemas.md#fileannotations.batchid), and the Synapse user who uploaded the sidecar as [`submittedBy`](reference/schemas.md#fileannotations.submittedby). The run then messages the project's [`notify`](reference/schemas.md#project.notify) lists with a link to the [report](contribute/after-the-run.md#the-report).

## Find your path

<div class="grid cards" markdown>

-   **Contribute data**

    ---

    For providers: send a batch and act on its report.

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

    Give a provider a bucket and a Synapse project, change the configuration, and deploy.

    - [Adding a provider](develop/add-a-provider.md)
    - [Changing the configuration](develop/change-config.md)
    - [Deploying](develop/deploy.md)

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
