---
hide:
  - navigation
  - toc
---

# rapid-infra

rapid-infra gives each RAPID data provider an S3 bucket and a Synapse project, declared in two YAML config files and deployed from each merge into the environment's branch.
A contributor uploads a [batch](reference/glossary.md#batch)'s files straight to the provider's bucket, with [upload credentials](reference/glossary.md#upload-credentials) from the project's [`sts`](reference/glossary.md#sts-folder) folder, and the batch's [sidecar](reference/glossary.md#sidecar) last.
The sidecar's arrival indexes the batch into the project: each file becomes a Synapse file at the same path, pointing at the S3 object.
The bucket accepts each new file, and refuses any upload that would read, delete or overwrite an object.

[How do I upload a batch?](contribute/index.md){ .md-button .md-button--primary }
[Who can read the data?](how-it-works/access.md){ .md-button }
[How do I add a provider?](develop/add-a-provider.md){ .md-button }

## One batch, in the bucket and in Synapse

```text title="In the provider's bucket, uploaded with upload credentials from the sts folder"
s3://rapid-dev-provider-example/example-source/batch-01/
├── docs/README.txt
├── fhir/Patient.ndjson
├── registry/visits.csv
└── _sidecar.json            ← uploaded last
```

```text title="In the provider's Synapse project, once the sidecar's run is over"
RAPID dev provider examples/
├── sts/                    ← issues upload credentials, and stays empty
└── example-source/
    └── batch-01/
        ├── docs/README.txt
        ├── fhir/Patient.ndjson
        └── registry/visits.csv
```

Each batch goes to its RDDC batch location, [`s3://<bucket>/<sourceId>/<batchId>/`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar).
The [sync pipeline](how-it-works/sync.md) checks the sidecar with the RDDC model's validator, then indexes every file the sidecar lists, as the bucket's [service account](reference/glossary.md#service-account), and copies no data.
The [audit trail](how-it-works/access.md#the-audit-trail) records each read and write of the bucket's objects.

## Find your path

<div class="grid cards" markdown>

-   **Contribute data**

    ---

    For contributors: get upload credentials and upload a batch.

    - [Before you start](contribute/index.md)
    - [Uploading a batch](contribute/upload-with-other-tools.md)

-   **How it works**

    ---

    For evaluators: what one deploy makes, who can read and write, what Synapse gets, and how a batch is indexed.

    - [How it works](how-it-works/index.md)
    - [Storage and access](how-it-works/access.md)
    - [What Synapse gets](how-it-works/synapse.md)
    - [The sync pipeline](how-it-works/sync.md)

-   **Develop**

    ---

    Give a provider a bucket and a Synapse project, change the configuration, and deploy.

    - [Adding a provider](develop/add-a-provider.md)
    - [Changing the configuration](develop/change-config.md)
    - [Deploying](develop/deploy.md)

-   **Reference**

    ---

    Every key of the two config files, and the terms these pages use.

    - [`config/aws/{env}.yaml`](reference/schemas.md#awsconfig)
    - [`config/synapse/{env}.yaml`](reference/schemas.md#synapsetemplate)
    - [Glossary](reference/glossary.md)

</div>
