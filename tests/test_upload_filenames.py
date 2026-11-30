"""An uploaded file keeps its name however the client wrote it in the part's Content-Disposition.

backend-cumplify sends the files with System.Net.Http, which writes a name with an accent as an RFC 2047
encoded-word in ``filename`` and again in ``filename*``. The test client writes it as UTF-8 bytes, the way a
browser does, so ``files=`` cannot reproduce what the backend sends: these tests post raw bodies with the headers
in ``data/dotnet_content_dispositions.json``, which are the literal output of
``MultipartFormDataContent.Add(part, "files", filename)`` on .NET 10 for each name.
"""

import json
import logging
from io import BytesIO
from pathlib import Path

import pytest
from chat_http import HEADERS, configure
from fastapi.testclient import TestClient
from starlette.datastructures import Headers, UploadFile
from test_documentary_situation import RecordingExtractor
from test_evidence_review_request import ScriptedReviewer, _plain_judgment, _review

from ia_cumplify.adapters.inbound.http.app import create_app
from ia_cumplify.adapters.inbound.http.dependencies import get_documentary_situation_extractor, get_evidence_reviewer
from ia_cumplify.adapters.inbound.http.uploads import sent_filename

REVIEW = "/api/v1/evidence-reviews"
SITUATION = "/api/v1/company-profiles/documentary-situation"
EXTRACT = "/api/v1/documents/extract"
BOUNDARY = "LIMITE"
DOTNET = json.loads((Path(__file__).parent / "data" / "dotnet_content_dispositions.json").read_text(encoding="utf-8"))
DISPOSITION = {item["filename"]: item["content_disposition"] for item in DOTNET}
ACCENTED = "nómina año 2026.csv"
CSV = "Ana;1-9\nLuis;2-7".encode()


def test_the_fixtures_are_what_system_net_http_writes():
    # An accent goes as an encoded-word plus filename*; a plain name goes as it is, and filename* comes anyway.
    assert DISPOSITION["informe-ejecución.docx"] == (
        'form-data; name=files; filename="=?utf-8?B?aW5mb3JtZS1lamVjdWNpw7NuLmRvY3g=?="; '
        "filename*=utf-8''informe-ejecuci%C3%B3n.docx"
    )
    assert DISPOSITION["informe ejecucion.docx"] == (
        "form-data; name=files; filename=\"informe ejecucion.docx\"; filename*=utf-8''informe%20ejecucion.docx"
    )
    assert max(len(name) for name in DISPOSITION) == 254


@pytest.mark.parametrize("filename", sorted(DISPOSITION))
def test_a_review_pairs_each_file_by_the_name_the_backend_sent(monkeypatch, filename):
    review = _review(files=[{"id": "file-1", "filename": filename}])

    response = _post_raw(monkeypatch, REVIEW, {"review": review}, [(DISPOSITION[filename], b"x")])

    assert response.status_code == 200, response.text
    assert [item["filename"] for item in response.json()["files"]] == [filename]


def test_a_review_reads_a_file_whose_name_has_accents(monkeypatch, caplog):
    reviewer = ScriptedReviewer(_plain_judgment())
    review = _review(files=[{"id": "file-1", "filename": ACCENTED}])

    with caplog.at_level(logging.INFO):
        response = _post_raw(monkeypatch, REVIEW, {"review": review}, [(DISPOSITION[ACCENTED], CSV)], reviewer=reviewer)

    assert response.status_code == 200, response.text
    assert response.json()["files"] == [
        {"id": "file-1", "filename": ACCENTED, "status": "read", "truncated": False, "detail": None}
    ]
    # The extension survived, so the extractor read the CSV and the model received its text under the real name.
    [subject] = reviewer.subjects
    assert [(item.filename, item.status) for item in subject.files] == [(ACCENTED, "read")]
    assert "nómina" not in caplog.text and "=?utf-8" not in caplog.text


def test_a_review_with_two_accented_names_pairs_each_with_its_content(monkeypatch):
    reviewer = ScriptedReviewer(_plain_judgment())
    names = [ACCENTED, "diseño año.pdf"]
    review = _review(files=[{"id": f"file-{index}", "filename": name} for index, name in enumerate(names, start=1)])
    parts = [(DISPOSITION["diseño año.pdf"], b"%PDF-no"), (DISPOSITION[ACCENTED], CSV)]

    response = _post_raw(monkeypatch, REVIEW, {"review": review}, parts, reviewer=reviewer)

    assert response.status_code == 200, response.text
    assert [(item["filename"], item["status"]) for item in response.json()["files"]] == [
        (ACCENTED, "read"),
        ("diseño año.pdf", "error"),
    ]


def test_the_documentary_situation_pairs_files_by_the_name_the_backend_sent(monkeypatch):
    extractor = RecordingExtractor()
    names = [ACCENTED, "plain.pdf", "balance; año 2026.xlsx"]
    situation = {"files": [{"id": f"file-{index}", "filename": name} for index, name in enumerate(names, start=1)]}
    parts = [(DISPOSITION[name], CSV if name == ACCENTED else b"x") for name in names]

    response = _post_raw(monkeypatch, SITUATION, {"situation": situation}, parts, extractor=extractor)

    assert response.status_code == 200, response.text
    assert [item["filename"] for item in response.json()["files"]] == names
    assert response.json()["files"][0]["status"] == "read"
    [subject] = extractor.subjects
    assert [item.filename for item in subject.files] == names


def test_a_knowledge_base_document_keeps_its_name_and_its_extension(monkeypatch):
    disposition = DISPOSITION[ACCENTED].replace("name=files;", "name=file;")

    response = _post_raw(monkeypatch, EXTRACT, {}, [(disposition, CSV)])

    assert response.status_code == 200, response.text
    assert response.json()["filename"] == ACCENTED
    assert response.json()["status"] == "read"


def test_a_name_sent_as_utf8_bytes_arrives_as_before(monkeypatch):
    # The way a browser and the test client write it. Starlette already decodes it: nothing is decoded twice.
    configure(monkeypatch)
    app = create_app()
    app.dependency_overrides[get_evidence_reviewer] = lambda: ScriptedReviewer(_plain_judgment())
    names = [ACCENTED, "acta 100%.csv", "=?utf-8?B?abc?= final.csv"]
    review = _review(files=[{"id": f"file-{index}", "filename": name} for index, name in enumerate(names, start=1)])
    files = [("files", (name, CSV, "application/octet-stream")) for name in names]

    with TestClient(app) as client:
        response = client.post(REVIEW, headers=HEADERS, data={"review": json.dumps(review)}, files=files)
        extracted = client.post(EXTRACT, headers=HEADERS, files={"file": (ACCENTED, CSV)})

    assert response.status_code == 200, response.text
    assert [(item["filename"], item["status"]) for item in response.json()["files"]] == [(name, "read") for name in names]
    assert (extracted.json()["filename"], extracted.json()["status"]) == (ACCENTED, "read")


@pytest.mark.parametrize(
    "extended",
    [
        "utf-8''%FF%FE.csv",  # not UTF-8
        "klingon''otra.csv",  # a charset RFC 5987 does not name
        "utf-8'otra.csv",  # one quote missing
        "utf-8''",  # nothing after the quotes
        "utf-8''nómina.csv",  # not percent-encoded
    ],
)
def test_a_filename_star_that_does_not_decode_leaves_the_plain_name(monkeypatch, extended):
    review = _review(files=[{"id": "file-1", "filename": "acta.csv"}])
    disposition = f'form-data; name=files; filename="acta.csv"; filename*={extended}'

    response = _post_raw(monkeypatch, REVIEW, {"review": review}, [(disposition, CSV)])

    assert response.status_code == 200, response.text
    assert response.json()["files"][0]["filename"] == "acta.csv"


@pytest.mark.parametrize(
    "plain",
    [
        "=?utf-8?B?no-es-base64!?=",  # a broken encoded-word
        "=?utf-8?B?/w==?=",  # base64 of a byte that is not UTF-8
        "=?klingon?B?YWN0YS5jc3Y=?=",  # an unexpected charset
    ],
)
def test_an_encoded_word_that_does_not_decode_is_rejected_like_any_unlisted_name(monkeypatch, plain):
    review = _review(files=[{"id": "file-1", "filename": "acta.csv"}])

    response = _post_raw(monkeypatch, REVIEW, {"review": review}, [(f'form-data; name=files; filename="{plain}"', CSV)])

    assert response.status_code == 422
    assert response.json() == {"detail": "An uploaded file is not listed in the review."}


def test_the_usual_checks_run_on_the_decoded_name(monkeypatch):
    review = _review(files=[{"id": "file-1", "filename": "acta.csv"}])
    listed = "form-data; name=files; filename=x; filename*=utf-8''carpeta%2Fsub%5Cacta.csv"
    unlisted = "form-data; name=files; filename=\"acta.csv\"; filename*=utf-8''otra.csv"
    blank = "form-data; name=file; filename=\"acta.csv\"; filename*=utf-8''%0A"

    # A path in the decoded name is reduced to its last segment, like a path sent in the plain name.
    assert _post_raw(monkeypatch, REVIEW, {"review": review}, [(listed, CSV)]).status_code == 200
    # filename* wins over filename, so the name that has to be in the JSON is the decoded one.
    rejected = _post_raw(monkeypatch, REVIEW, {"review": review}, [(unlisted, CSV)])
    assert (rejected.status_code, rejected.json()["detail"]) == (422, "An uploaded file is not listed in the review.")
    assert _post_raw(monkeypatch, EXTRACT, {}, [(blank, CSV)]).status_code == 422


def test_a_semicolon_or_filename_star_inside_the_quoted_name_is_part_of_the_name(monkeypatch):
    name = "a; filename*=utf-8''otra.csv"
    review = _review(files=[{"id": "file-1", "filename": name}])

    response = _post_raw(monkeypatch, REVIEW, {"review": review}, [(f'form-data; name=files; filename="{name}"', CSV)])

    assert response.status_code == 200, response.text
    assert response.json()["files"][0]["filename"] == name


@pytest.mark.parametrize(
    ("plain", "disposition", "expected"),
    [
        # Without filename*, an encoded-word name is decoded: base64 and quoted-printable, one word or several.
        ("=?utf-8?B?bsOzbWluYS5jc3Y=?=", "form-data; name=files", "nómina.csv"),
        ("=?iso-8859-1?Q?n=F3mina_a=F1o.csv?=", "form-data; name=files", "nómina año.csv"),
        ("=?utf-8?B?bsOzbWk=?= =?utf-8?B?bmEuY3N2?=", "form-data; name=files", "nómina.csv"),
        # Anything that is not only encoded-words is left as it came.
        ("=?utf-8?B?bsOzbWluYS5jc3Y=?= final.csv", "form-data; name=files", "=?utf-8?B?bsOzbWluYS5jc3Y=?= final.csv"),
        ("informe =?final?=.csv", "form-data; name=files", "informe =?final?=.csv"),
        ("acta.csv", "", "acta.csv"),
        # filename* is read whatever its case and its quotes, and the first one counts.
        ("x", "form-data; name=files; FileName*=UTF-8''n%C3%B3mina.csv", "nómina.csv"),
        ("x", "form-data; name=files; filename*=\"utf-8'es'n%C3%B3mina.csv\"", "nómina.csv"),
        ("x", "form-data; name=files; filename*=iso-8859-1''n%F3mina.csv; filename*=utf-8''otra.csv", "nómina.csv"),
    ],
)
def test_the_name_of_a_part(plain, disposition, expected):
    upload = UploadFile(file=BytesIO(b""), filename=plain, headers=Headers({"content-disposition": disposition}))

    assert sent_filename(upload) == expected


def test_a_part_without_a_filename_has_none():
    assert sent_filename(UploadFile(file=BytesIO(b""), filename=None, headers=Headers({}))) is None


def _post_raw(monkeypatch, path, fields, parts, *, reviewer=None, extractor=None):
    """Post a multipart body written by hand: each field as JSON, and each file part with the given Content-Disposition."""
    configure(monkeypatch)
    app = create_app()
    app.dependency_overrides[get_evidence_reviewer] = lambda: reviewer or ScriptedReviewer(_plain_judgment())
    app.dependency_overrides[get_documentary_situation_extractor] = lambda: extractor or RecordingExtractor()
    chunks = []
    for name, value in fields.items():
        head = f"--{BOUNDARY}\r\nContent-Type: application/json; charset=utf-8\r\nContent-Disposition: form-data; name={name}\r\n\r\n"
        chunks.append(head.encode() + json.dumps(value).encode("utf-8") + b"\r\n")
    for disposition, content in parts:
        head = f"--{BOUNDARY}\r\nContent-Type: application/octet-stream\r\nContent-Disposition: {disposition}\r\n\r\n"
        chunks.append(head.encode("utf-8") + content + b"\r\n")
    chunks.append(f"--{BOUNDARY}--\r\n".encode())
    headers = {**HEADERS, "Content-Type": f'multipart/form-data; boundary="{BOUNDARY}"'}
    with TestClient(app) as client:
        return client.post(path, headers=headers, content=b"".join(chunks))
