# syntax=docker/dockerfile:1
# The apply executor's Lambda image: Python 3.13, the Pulumi CLI (for the Automation API and its
# dynamic-provider host), and synapseformation. The Pulumi tarball is checked against its
# published SHA-256 before it is unpacked.
FROM public.ecr.aws/lambda/python:3.13

ARG PULUMI_VERSION=3.280.0
ARG PULUMI_SHA256=f964ca7f939b6a991ed69708f8635b873bcebdef5b0e4d01f7fcf50a87d89642
RUN python3 - <<PY
import hashlib, io, tarfile, urllib.request
url = "https://get.pulumi.com/releases/sdk/pulumi-v${PULUMI_VERSION}-linux-x64.tar.gz"
data = urllib.request.urlopen(url, timeout=120).read()
assert hashlib.sha256(data).hexdigest() == "${PULUMI_SHA256}", "Pulumi tarball checksum mismatch"
tarfile.open(fileobj=io.BytesIO(data)).extractall("/opt", filter="data")
PY
ENV PATH=/opt/pulumi:${PATH} \
    HOME=/tmp \
    PULUMI_HOME=/tmp/pulumi-home \
    PULUMI_SKIP_UPDATE_CHECK=true \
    PULUMI_DISABLE_AUTOMATIC_PLUGIN_ACQUISITION=true

COPY requirements.txt synapseformation-*.whl ./
RUN pip install --no-cache-dir -r requirements.txt synapseformation-*.whl \
    # synapseclient's wheel installs a sample home/runner/.synapseConfig: no credential but the run's
    && rm -rf /var/lang/home ./*.whl
COPY apply.py synapse_stack.py task_run.py telemetry.py ${LAMBDA_TASK_ROOT}/
CMD ["apply.handler"]
