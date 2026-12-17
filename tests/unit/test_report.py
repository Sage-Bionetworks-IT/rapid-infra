import json

import pytest

import report

RUN = {
    "run_id": "run-1",
    "prefix": "source-a/b01/",
    "storage": {"report_folder_id": "syn5"},
    "notify": {"contributors": ["2000001"], "failure": ["1000005", "2000001"], "success": []},
}


class FakeSynapse:
    def __init__(self):
        self.posts = []

    async def rest_post_async(self, uri, body=None, retry_policy=None):
        self.posts.append((uri, json.loads(body), retry_policy))


@pytest.fixture
def uploads(monkeypatch):
    """Each text uploaded to Synapse, and where."""
    uploaded = []

    async def upload(syn, text, **kwargs):
        uploaded.append((text, kwargs))
        return f"handle-{len(uploaded)}"

    monkeypatch.setattr(report, "multipart_upload_string_async", upload)
    return uploaded


@pytest.mark.parametrize(
    "prefix, name",
    [("source-a/b01/", "intake-report source-a b01"), ("src/b:1/", "intake-report src b_1")],
)
def test_a_report_is_named_after_its_batchs_folder(prefix, name):
    assert report.report_name(prefix) == name


def test_the_csv_has_every_column_and_no_cell_a_spreadsheet_runs():
    rows = [
        {
            "relativePath": "+a.csv",
            "status": "REGISTERED",
            "entityId": "syn9.1",
            "message": "created",
        },
        {"relativePath": "b.csv", "status": "UNEXPECTED", "message": '=HYPERLINK("x") \\ end'},
    ]
    assert report.csv_text(rows).splitlines() == [
        "relativePath,status,expectedSize,observedSize,expectedMd5,entityId,message",
        "+a.csv,REGISTERED,,,,syn9.1,created",
        # A quote and a backslash are escaped, as Synapse reads them
        'b.csv,UNEXPECTED,,,,,\'=HYPERLINK(\\"x\\") \\\\ end',
    ]


def test_the_report_is_a_recordset_in_synapses_own_storage(uploads, monkeypatch):
    stored = []

    class FakeRecordSet:
        def __init__(self, **kwargs):
            stored.append(kwargs)

        def store(self, synapse_client):
            return "the record set"

    monkeypatch.setattr(report, "RecordSet", FakeRecordSet)
    assert report.store_report(FakeSynapse(), RUN, []) == "the record set"
    ((text, where),) = uploads
    assert text.startswith("relativePath,") and where["storage_location_id"] == 1
    assert where["dest_file_name"] == "intake-report source-a b01.csv"
    assert stored[0]["name"] == "intake-report source-a b01" and stored[0]["parent_id"] == "syn5"
    assert stored[0]["data_file_handle_id"] == "handle-1" and stored[0]["upsert_keys"] == [
        "relativePath"
    ]


def test_a_message_goes_once_to_each_principal_of_the_outcomes_lists(uploads):
    syn = FakeSynapse()
    assert report.send_message(syn, RUN, "SUCCEEDED_WITH_FINDINGS", "syn7") == 2
    ((uri, body, retry),) = syn.posts
    assert uri == "/message" and body["recipients"] == ["2000001", "1000005"]
    assert body["subject"] == "RAPID intake: succeeded with findings"
    assert body["fileHandleId"] == "handle-1" and retry == report.MESSAGE_RETRY
    text = uploads[0][0]
    assert "https://www.synapse.org/Synapse:syn7" in text and "Run ID: run-1" in text


def test_no_one_is_messaged_when_the_outcomes_lists_are_empty(uploads):
    syn = FakeSynapse()
    assert report.send_message(syn, RUN, "SUCCEEDED", "syn7") == 0
    assert syn.posts == [] and uploads == []
