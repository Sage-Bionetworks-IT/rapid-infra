---
hide:
  - navigation
  - toc
---

# rapid-infra

rapid-infra gives each RAPID provider an S3 bucket and a Synapse project, declared in two YAML config files and deployed on every merge.
A contributor uploads a [batch](reference/glossary.md#batch)'s files straight to the provider's bucket, with [upload credentials](reference/glossary.md#upload-credentials) from the project's [`sts`](reference/glossary.md#sts-folder) folder.
The bucket accepts each new file, and refuses any upload that would read, delete or overwrite an object.

[How do I upload a batch?](contribute/index.md){ .md-button .md-button--primary }
[Who can read the data?](how-it-works/access.md){ .md-button }
[How do I add a provider?](develop/add-a-provider.md){ .md-button }

## One batch in the bucket

```text title="In the provider's bucket, uploaded with upload credentials from the sts folder"
s3://rapid-dev-provider-example/example-source/batch-01/
├── docs/README.txt
├── fhir/Patient.ndjson
└── registry/visits.csv
```

Each batch goes to its RDDC batch location, [`s3://<bucket>/<sourceId>/<batchId>/`](https://sage-bionetworks.github.io/rddc-model/reference.html#sidecar).
The uploaded files stay objects in the bucket, and are not registered in Synapse.
The [audit trail](how-it-works/access.md#the-audit-trail) records each write, and the [replica](how-it-works/index.md#one-stack-per-environment) keeps a copy in another region.

## Find your path

<div class="grid cards" markdown>

-   **Contribute data**

    ---

    For contributors: get upload credentials and upload a batch.

    - [Before you start](contribute/index.md)
    - [Uploading a batch](contribute/upload-with-other-tools.md)

-   **How it works**

    ---

    For evaluators: what one deploy makes, who can read and write, and what Synapse gets.

    - [How it works](how-it-works/index.md)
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

    Every key of the two config files, and the terms these pages use.

    - [`config/aws/{env}.yaml`](reference/schemas.md#awsconfig)
    - [`config/synapse/{env}.yaml`](reference/schemas.md#synapsetemplate)
    - [Glossary](reference/glossary.md)

</div>
