"""Local manifest operations and source integrity checks."""

from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
import re

from pdf_ingestion import ExtractedPage, extract_pages
from .schemas import Document, Manifest


ROOT = Path(__file__).resolve().parents[1]
DEFAULT = Path(__file__).resolve().parent / "datasets" / "manifest.json"


def digest(data):
    return sha256(data).hexdigest()


def source_pages(path, data=None):
    data = path.read_bytes() if data is None else data
    if path.suffix.lower() == ".pdf":
        return extract_pages(data)
    if path.suffix.lower() != ".txt":
        raise ValueError("Use a PDF or a UTF-8 text fixture.")
    parts = re.split(r"\f|(?m:^===[ \t]*PAGE[ \t]*===[ \t]*\r?$)", data.decode("utf-8-sig"))
    return tuple(ExtractedPage(index, text.strip(), False) for index, text in enumerate(parts, 1))


def atomic_json(path, model, *, replace=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as handle:
            temp = Path(handle.name)
            handle.write(model.model_dump_json(indent=2) + "\n")
        if replace:
            temp.replace(path)
        else:
            path.hardlink_to(temp)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


class Dataset:
    def __init__(self, manifest=DEFAULT, root=ROOT):
        self.path = Path(manifest).resolve()
        self.root = Path(root).resolve()

    def load(self):
        return Manifest.model_validate_json(self.path.read_bytes()) if self.path.exists() else Manifest()

    def resolve(self, relative):
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("The source must stay within the selected workspace root.")
        return path

    def document(self, identifier):
        entry = next((item for item in self.load().documents if item.document_id == identifier), None)
        if entry is None:
            raise ValueError(f"Unknown document ID: {identifier}")
        return entry

    def verified_source(self, entry):
        path = self.resolve(entry.path)
        content = path.read_bytes()
        if digest(content) != entry.sha256:
            raise ValueError(f"SHA-256 mismatch for {entry.document_id}. Restore the registered source.")
        pages = source_pages(path, content)
        if len(pages) != entry.page_count:
            raise ValueError(f"Page count mismatch for {entry.document_id}.")
        return path, content, pages

    def register(self, path, identifier, *, filename=None, **fields):
        path = Path(path).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("Place the local evaluation source within the selected workspace root first.")
        manifest = self.load()
        content = path.read_bytes()
        item = Document(document_id=identifier, filename=filename or path.name,
                        path=path.relative_to(self.root).as_posix(), sha256=digest(content),
                        page_count=len(source_pages(path, content)), **fields)
        self.save(manifest, [*manifest.documents, item])
        return item

    def save(self, current, documents):
        manifest = Manifest(dataset_version=current.dataset_version + 1, documents=documents)
        atomic_json(self.path, manifest, replace=True)

    def annotation_path(self, identifier, version):
        return self.path.parent / "annotations" / identifier / f"v{version}.json"
