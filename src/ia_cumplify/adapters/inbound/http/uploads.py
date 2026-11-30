"""The filename a client meant for an uploaded part.

Starlette reads only the ``filename`` parameter of a part's Content-Disposition, as UTF-8 bytes. A browser, and
the test client, write a name with an accent there as it is, so it arrives intact. System.Net.Http, which
backend-cumplify uses, writes it twice instead: as an RFC 2047 encoded-word in ``filename`` and percent-encoded in
``filename*`` (RFC 5987). Read the Starlette way, "informe-ejecución.docx" arrives as
"=?utf-8?B?aW5mb3JtZS1lamVjdWNpw7NuLmRvY3g=?=": it matches no ``files[].filename`` of the JSON and has lost its
extension.
"""

import base64
import binascii
import re
from urllib.parse import unquote_to_bytes

from starlette.datastructures import UploadFile

# RFC 5987 asks for these two in ``filename*``. RFC 2047 allows any charset, but nothing else is expected here.
_CHARSETS = frozenset({"utf-8", "iso-8859-1", "us-ascii"})
_ENCODED_WORD = re.compile(r"=\?([^?\s]+)\?([BbQq])\?([^?\s]*)\?=")


def sent_filename(upload: UploadFile) -> str | None:
    """The part's filename: ``filename*`` if it decodes, else an encoded-word ``filename`` decoded, else Starlette's.

    The checks each endpoint applies to an uploaded name (last path segment, length, a match in the JSON) run on
    what this returns, so they see the decoded name. A value that does not decode is not an error here: the name
    Starlette read is returned, and those checks reject it.
    """
    extended = _extended_filename(upload.headers.get("content-disposition", ""))
    if extended is not None:
        return extended
    name = upload.filename
    if name is None:
        return None
    decoded = _decoded_words(name)
    return name if decoded is None else decoded


def _extended_filename(disposition: str) -> str | None:
    """``filename*=charset'language'percent-encoded``, decoded. None if the part has none or it does not decode.

    Only this parameter is taken from the raw header: Starlette exposes headers as Latin-1, so a plain ``filename``
    read from here would garble the UTF-8 name a browser sends, which ``upload.filename`` already has right.
    """
    value = _parameters(disposition).get("filename*")
    if value is None:
        return None
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    charset, first_quote, rest = value.partition("'")
    _language, second_quote, encoded = rest.partition("'")
    if not (first_quote and second_quote and encoded and encoded.isascii()):
        return None
    return _text(unquote_to_bytes(encoded), charset)


def _parameters(disposition: str) -> dict[str, str]:
    """The parameters of a Content-Disposition value. A semicolon inside a quoted string does not split them."""
    pieces: list[str] = []
    current: list[str] = []
    quoted = escaped = False
    for character in disposition:
        if quoted:
            current.append(character)
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                quoted = False
        elif character == ";":
            pieces.append("".join(current))
            current = []
        else:
            quoted = character == '"'
            current.append(character)
    pieces.append("".join(current))
    parameters: dict[str, str] = {}
    for piece in pieces[1:]:
        key, separator, value = piece.partition("=")
        if separator:
            parameters.setdefault(key.strip().lower(), value.strip())
    return parameters


def _decoded_words(name: str) -> str | None:
    """A name made only of RFC 2047 encoded-words, decoded. None for any other name, or if a word does not decode."""
    words = name.split()
    if not words:
        return None
    decoded: list[str] = []
    for word in words:
        match = _ENCODED_WORD.fullmatch(word)
        if match is None:
            return None
        charset, encoding, payload = match.groups()
        try:
            if encoding in "Bb":
                raw = base64.b64decode(payload, validate=True)
            else:
                raw = binascii.a2b_qp(payload.encode("ascii"), header=True)
        except ValueError:  # binascii.Error and UnicodeEncodeError are ValueErrors
            return None
        text = _text(raw, charset)
        if text is None:
            return None
        decoded.append(text)
    # RFC 2047: the white space between two encoded-words is not part of the text.
    return "".join(decoded)


def _text(raw: bytes, charset: str) -> str | None:
    if charset.lower() not in _CHARSETS:
        return None
    try:
        return raw.decode(charset)
    except UnicodeDecodeError:
        return None
