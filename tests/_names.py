"""Names that must never appear in public files. Kept encoded so the public tree does not spell them out."""
import base64

PRIVATE = [base64.b64decode(b).decode() for b in (b'ZmFybWFsaW5r',)]
PRIVATE_RE = '|'.join(PRIVATE)
