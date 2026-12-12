# rapid-infra as a Synapse executor

!!! warning "Proposal"
    A design under review, on branch `dpe-1874-executor-poc`.

rapid-infra is the bridge into the RAPID ecosystem: YAML config in this repo, validated by the JSON Schemas in [`schema/src/`](https://github.com/Sage-Bionetworks-IT/rapid-infra/tree/dev/schema/src), declares a provider's AWS resources and its Synapse project. Synapse owns identity, consent, audit and task state. Two executors registered with Synapse do the work, each acting only as the user who consented, with that user's delegated token for one run.

| Concern | Owner |
|---|---|
| Identity, consent, audit, task and run status | Synapse ([INTAKE 09](https://sagebionetworks.jira.com/wiki/pages/viewpage.action?pageId=4996497410), [INTAKE 10](https://sagebionetworks.jira.com/wiki/pages/viewpage.action?pageId=4999184424)) |
| AWS resources | One Pulumi stack per environment (`infra/`), run with an AWS role, never with a Synapse credential |
| A provider's Synapse project | `rapid-infra-apply`: synapseformation, one Pulumi stack per project, run as the project's data manager |
| Registering a submitted batch | `rapid-intake`: the existing pipeline, invoked per submission ([INTAKE 08](https://sagebionetworks.jira.com/wiki/pages/viewpage.action?pageId=4995907667)) |

The *data manager* of a bucket ([`data_manager_id`](../reference/schemas.md#bucket.data_manager_id)) is the person whose consent both executors act on. Every Synapse write is made as them, with the executor's client recorded as the actor (INTAKE 09 §3.3 rule 4). There is no service account and no personal access token (D-1, D-12).

This design builds on the INTAKE 08, 09 and 10 baseline. It keeps the intake executor and the HTTPS executors that [INTAKE 11](https://sagebionetworks.jira.com/wiki/pages/viewpage.action?pageId=5006524426) §4 removes (D-16): adopting D-16 instead moves registration into the Cirro workflow and drops `rapid-intake`.

## Decisions

- **One engine, two programs.** Pulumi creates the AWS resources (CI's role) and, through synapseformation, each project's Synapse resources (the apply executor, with the data manager's token). Their state is apart in one bucket: `/aws` and `/synapse`, which the executor's role cannot write outside of. Both encrypt Pulumi secrets with a KMS key (`awskms://alias/rapid-<env>-pulumi`). The CDK app is removed.
- **synapseformation gets what the setup script had.** Upstream additions, on synapseformation branch `rapid-storage-locations`:
    - `storage_location` and `upload_destination` resource types;
    - `exclusive: true` ACLs: the entity's sharing becomes exactly the template's, and a principal shared by hand is removed;
    - `depends_on`, so the `sts` folder's ACL is set before its STS location;
    - `SYNAPSEFORMATION_REQUIRE_TOKEN`, which refuses any credential but `SYNAPSE_AUTH_TOKEN`;
    - `SYNAPSEFORMATION_ENDPOINT`, the Synapse stack it applies to.
- **Config stays the declared input.** `Project` keeps its snake_case keys. `src/synapse_template.py` compiles each project to a synapseformation template whose every reference is a `!Ref` to a resource in it, never a Synapse ID, so a template cannot reach another project. The data manager then saves INTAKE 08's Upload Task from what apply created, with their own credentials (`tools/data_manager.py`). `runAsPrincipalId` is never in YAML: only that person can save it, and never with a run's token (INTAKE 09 §3.3 rule 1, Requirement 2).
- **Executors and scopes**, each with its own OAuth client, verified by ACT (INTAKE 10 §3):
    - `rapid-infra-apply`: `view` and `modify`, without `download`.
    - `rapid-intake`: `view`, `download` (to read the sidecar through Synapse), `modify`. No `s3:GetObject` on any provider bucket (INTAKE 08 §2, R-TEC-26).
- **Tokens never enter workflow state.** Synapse invokes the executor's Invoke function with `{taskId, runId, subjectToken}`. Invoke then:
    1. verifies T1 (signature, `aud`, `may_act`'s `client_id`, `exp`, and its `synapse_task_id` and `synapse_run_id`, which must be the body's `taskId` and `runId`) and does Leg 2;
    2. writes T2 and R to a secret of that invocation, `rapid-<env>/run/<executorId>/<execution name>`, under its own KMS key, which only that executor's functions and Cleanup can read;
    3. starts the execution with `{taskId, taskRunId, tokenRef}`.

    Invoke answers 401 to every `invalid_grant` from Leg 2, where INTAKE 10 has an executor answer 409 to a replayed T1.
    Synapse records a 409 as accepted, so a run whose exchange Synapse refused (consent revoked, a disabled user, a run it will not start) would stay `RUNNING` with no executor.
    A 401 moves a run to `NEEDS_ATTENTION` only while it is `PENDING`, and a true replay's run is `RUNNING` already, so a replay is unaffected.

    A Cirro launch's body is `{subjectToken, input}`, with no Synapse ID, since its parameters pass through the Cirro SaaS.
    The cirro stub verifies T1 the same way and takes the run from its `synapse_task_id` and `synapse_run_id`.

    A retry or redrive is a new invocation with a new secret, so names never collide (Secrets Manager reserves a deleted name for up to 30 days).
    An EventBridge rule on every stopped execution (succeeded, failed, timed out, aborted) has Cleanup complete the run `FAILED` if nothing completed it, which revokes R, and then delete the secret without recovery.
    A Catch alone misses aborts and timeouts.

- **Nothing refreshes T2.** Synapse issues every run a refresh token R with its T2, and T2 lasts 72 hours.
    A run's functions read T2 from the run's secret, so a run must finish within those 72 hours: `run_timeout_hours` is at most 71.
    A broker that refreshes R under a conditional write (INTAKE 10 §5 item 4, §6) is the upgrade path.
- **Intake is invoked per submission.** The contributor uploads data files to `<sourceId>/<batchId>/` with STS credentials, then submits the sidecar to the project's Upload Task, which stores it in the `submissions` folder and starts a run (INTAKE 08 §4.1).
    The executor reads the sidecar through Synapse and lists the batch folder (ListObjectVersions, no object read).
    `submittedBy` is the run's `submittedBy`, the user who submitted, so the CloudTrail trail, WaitForSubmitter, the recorder and their queue are gone.
- **Two storage locations, both the data manager's.** A non-STS location is the project's only upload destination, where files are registered. An STS location is the `sts` folder's, from which only `sts_acl`'s principals get upload credentials.
- **Guards that replace "the service account is the boundary":**
    - the project, bucket and IDs come from the Synapse task in the run context, never from the invocation body or the sidecar;
    - the apply executor creates a project, and never adopts one (synapseformation fails on a name clash);
    - Prepare refuses a sidecar outside the task's `submissions` folder, or in a project its data manager did not create;
    - Prepare keeps the creator check on the project and the storage location, which must be the data manager's own non-STS location on a configured bucket;
    - the schema rejects Synapse's public groups (273948, 273949) in any ACL.
- **Vanta's AWS tests are enforced before the deploy, and confirmed after.**
    - `infra/functions.function()` is the only way the program makes a Lambda, and it always adds a 365-day log group and a plain `Errors` metric alarm.
    - Every queue gets an age alarm.
    - Every bucket is versioned, HTTPS-only, Block-Public-Access, and replicated to another region.
    - `tests/unit/test_infra.py` asserts all of this with Pulumi mocks.
    - The Vanta MCP server is a check after the deploy, not the gate.
- **A run that succeeds starts the next task.** A project's [`next_task_template`](../reference/schemas.md#project.next_task_template) is its Upload Task's `nextTaskTemplate`.
    When a run completes `SUCCEEDED`, Synapse creates the next task in the project as the data manager, its `dataType` filled in with the run's `${sourceId}` and `${batchId}`, and starts its `ON_COMPLETED` run (INTAKE 09 §3.6).
    A run with findings, or one that failed, starts none, so the chain stops until the batch is submitted again and its run succeeds.
    In the PoC, the next task is a QC run of `cirro-qc-stub`, a stand-in for a Cirro pipeline.
    The QC and de-identification join (R-TEC-29) stays with Synapse.

## Controls in the RAPID boundary

| NIST SP 800-171 r3 | Mechanism | Check |
|---|---|---|
| 03.01.05 Least privilege | One role per function. Only Invoke creates run secrets, an executor's functions read only its own runs', and only Invoke and Cleanup delete them. No role reads a provider bucket's objects. The apply role writes only `/synapse` state. | `tests/unit/test_infra.py` |
| 03.01.05 Least privilege (Synapse) | Exclusive ACLs from config. The data manager keeps admin, and nothing else is shared. | the apply run's refresh and preview, each expecting no changes |
| 03.03.01, 03.03.02 Audit | Synapse records `runAs` and the actor on every call. CloudTrail records each secret's use. Step Functions logs every event but no input or output. One trace per run. | `aws/spans`, Logs Insights |
| 03.13.08, 03.13.11 Encryption | TLS-only policies on buckets, queues and topics. SSE-S3 on buckets. KMS keys for run secrets and Pulumi secrets. | Vanta |
| 03.13.10 Key management | Both KMS keys rotate yearly. | `aws kms get-key-rotation-status` |
| No token outside its secret | Executions carry `tokenRef`. The failure email has no input. Errors drop URL query strings. Apply checks its state holds no token. | `tools/check_no_token.py` |

## Requirements on Synapse and ACT

Not filed.
Listed so the gaps are explicit; PLFM-10220 provides 2 and 9.
1 and 3 block production, and none blocks the POC.

1. **No creator or admin bypass for file handles in RDDC storage locations** (D-6, R-TEC-13, [INTAKE 02](https://sagebionetworks.jira.com/wiki/pages/viewpage.action?pageId=4996595717) §5.5), with `requireEntityAuthorization` on each storage location apply creates. Today `GET /fileHandle/{id}/url` gives a file handle's creator a presigned URL with no ACL or AR check. The data manager creates every file handle, so the data manager can download every file.
2. **An execution consent cannot be created or renewed with a delegation token.** Otherwise apply, acting as the data manager, could consent to an executor that has `download`.
    PLFM-10220 provides it: a run's access token can neither record a consent nor start a run.
3. **ACT places the delegated-client AR (D-2) on each project** before its first registration, and intake refuses a project without it.
4. Answer INTAKE 02 §9 Q6: may an executor acting for a data manager change ACLs and storage locations of protected projects, or do those changes stay with ACT and a second person?
5. T2 is limited to its task's project (INTAKE 02 §9 Q4).
6. An external reference on `TaskRun`, such as the commit SHA applied.
7. Anyone with CREATE on a linked container may register file handles in its storage location (INTAKE 08 §3), but only together with 1, and only for keys under the location's base key and the container's own prefix. Until then both tasks of a project must run as the same data manager, its storage locations' creator.
8. Keep INTAKE 10's HTTPS endpoint executors (§3, §8 item 4), which INTAKE 11 §4 drops.
9. A way to start a config task after a merge: a data manager's `MANUAL` run, or a trigger a registered CI client can fire under the standing consent. Config tasks live in one control project per environment, since a task cannot exist before its project (INTAKE 09 §2).
    PLFM-10220 provides the data manager's `MANUAL` run (`POST /curation/task/{taskId}/run`).
10. ACT policy values: each client's scopes as above, and `maxDelegationLifetimeSeconds` long enough for an intake run. That value is also the consent's lifetime (INTAKE 09 §3.3 rule 5).

## Proof of concept

Environment `poc` (`config/aws/poc.yaml`, `config/synapse/poc.yaml`) in the DPE prod account (`dpe-prod-admin`), apart from the CDK sandbox. The project is private: no principal but the data manager, and no notifications.

**Stand-ins, outside D-12, that demonstrate the mechanism and not compliance:**

- Synapse's side (PLFM-10220) runs only on a developer stack that this account cannot reach, so there is no live run: Invoke, Prepare, Finalize and the cirro stub are tested against fake Synapse answers, and the executors' client IDs in `config/aws/poc.yaml` are placeholders.
- A config task, whose run applies a bucket's project, is an External Execution task of `rapid-infra-apply` in the control project (`control_project_id`), with `dataType` `config:<bucket>`. The data manager saves it and starts its `MANUAL` run; nothing starts one after a merge (Requirement 9).
- The provider bucket keeps SSE-S3. SSE-KMS (#6) needs Synapse's account granted the key.
- One replica bucket (us-west-2) serves every bucket. Its Vanta replication entity is deactivated as a replica.
- A folder whose first sidecar came before `received/` existed has no record: the first run after the deploy sets it. A migration would backfill each folder's record from its first receipt.

**Run it:**

```
AWS_PROFILE=dpe-prod-admin infra/bootstrap.sh poc
cd infra && AWS_PROFILE=dpe-prod-admin pulumi up --stack poc
python tools/data_manager.py --env poc --bucket <bucket> apply
python tools/data_manager.py --env poc --bucket <bucket> upload-task
python tools/contribute.py --endpoint <Synapse> --sts-folder <sts> --task <Upload Task> --attest <version> ./batch
python tools/check_no_token.py --env poc
```

**Results of the baseline PoC (before the TaskRun contract), 2026-12-12:**

The TaskRun-contract executors (Invoke, Prepare, Finalize, Apply, Cleanup and the cirro stub) are proven only by unit tests against fake Synapse answers.

- **AWS:** 93 resources from one stack.
- **Apply:** created the project and its 9 Synapse resources in 11 s. The live ACLs and both storage locations matched the template, and the stack's state held no token.
- **Intake:** registered the `good` fixture batch (3 files, `SUCCEEDED`) in 22 s, with `submittedBy` from Synapse, and published the report.
- **Later batches:** a later batch (`files-missing`) went up as a new version of the same submissions-folder file and ran as `tools/make_fixtures.py`'s `EXPECTED.md` says (`SUCCEEDED_WITH_FINDINGS`, one file `MISSING`). A changed sidecar for a folder already received was rejected. Prepare records the first sidecar of each folder (`received/` in the results bucket), so the rule is the folder's, not the file's.
- **Re-apply:** applying again changed nothing: 12 refreshes, no creates, updates or deletes.
- **Trace:** one trace from Invoke to Finalize, 122 spans across 5 functions.
- **Secrets:** every run's secret was deleted on stop, failed runs included.
- **Leak check:** `tools/check_no_token.py` found the token nowhere. It scanned 11 executions' histories, 11 log groups (654 span events among them), 23 run records and the Synapse stacks' state.
- **Dashboard:** `rapid-poc` shows intake and apply runs, the token secrets' lifecycle, spans by service and the run explorer.
- **Vanta** (MCP, after a resync): no `rapid-poc` resource fails a test.
    - The buckets pass encryption, versioning, Block Public Access, HTTPS only and cross-region replication. The replica is deactivated as a replica.
    - The log groups, `aws/spans` included, keep 365 days.
    - The 8 functions pass the error-rate test.
    - The cleanup DLQ passes the message-age test.
    - The CloudTrail Object Lock test doesn't apply: the executor has no trail.

## Open questions

- What a merge triggers (Requirement 9).
- D-16: keep `rapid-intake`, or register files in the Cirro workflow.
- Whether this design, which names open download paths (Requirements 1 and 7), belongs in a public repository.
- The DPE-1874 stack (#34 to #46) and this branch: this one replaces the CDK app the stack builds on.

## Sources

- The proposal, [PLFM-10220](https://sagebionetworks.jira.com/browse/PLFM-10220) ([page 4996530177](https://sagebionetworks.jira.com/wiki/pages/viewpage.action?pageId=4996530177)), which numbers the decisions D-1 to D-16 and the requirements R-TEC-*:
    - [INTAKE 02](https://sagebionetworks.jira.com/wiki/pages/viewpage.action?pageId=4996595717) (tokens and the delegated client);
    - [INTAKE 08](https://sagebionetworks.jira.com/wiki/pages/viewpage.action?pageId=4995907667) (the Upload Task);
    - [INTAKE 09](https://sagebionetworks.jira.com/wiki/pages/viewpage.action?pageId=4996497410) (tasks and consent);
    - [INTAKE 10](https://sagebionetworks.jira.com/wiki/pages/viewpage.action?pageId=4999184424) (executors);
    - [INTAKE 11](https://sagebionetworks.jira.com/wiki/pages/viewpage.action?pageId=5006524426) (D-16);
    - [SIDECAR INTAKE 02](https://sagebionetworks.jira.com/wiki/pages/viewpage.action?pageId=5007507538).
- [synapseformation](https://github.com/Sage-Bionetworks/synapseformation), [sage-seqera-harness](https://github.com/Sage-Bionetworks-Workflows/sage-seqera-harness).
