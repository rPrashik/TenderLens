"""Prepare or verify the separate Phase 3D.1 annotation lock without inference."""

import argparse
import json
from datetime import datetime
from types import SimpleNamespace

import pymupdf

from evaluation import annotations, freeze
from evaluation.dataset import Dataset, digest


PREPARATION = freeze.RELEASE.parent / "preparation"
PENDING = PREPARATION / "phase3d1-pending-lock.json"
APPROVED = PREPARATION / "phase3d1-reviewed-lock.json"


def snapshot(*, reviewed):
    dataset = Dataset()
    manifest = dataset.load()
    release_bytes = freeze.RELEASE.read_bytes()
    release = json.loads(release_bytes)
    differences = freeze.verify(release, dataset, code_only=True)
    if differences:
        raise ValueError("Release freeze mismatch: " + ", ".join(differences))
    if {entry.document_id for entry in manifest.documents} != release["annotations"].keys():
        raise ValueError("Dataset membership changed since the release freeze.")

    records = {}
    for entry in manifest.documents:
        identifier = entry.document_id
        frozen = release["annotations"][identifier]
        if (entry.sha256, entry.dataset_split) != (frozen["source_sha256"], frozen["split"]):
            raise ValueError(f"Source or split changed: {identifier}")
        annotation = annotations.load(dataset, entry)
        if identifier not in freeze.SEALED:
            annotation_hash = digest(annotation.model_dump_json().encode()) if annotation else None
            if (entry.annotation_status, entry.annotation_version, annotation_hash) != (
                frozen["status"], frozen["version"], frozen["annotation_hash"]
            ):
                raise ValueError(f"An annotation outside Phase 3D.1 changed: {identifier}")
            continue

        if annotation is None:
            raise ValueError(f"Missing annotation: {identifier}")
        eligibility = annotation.tasks["eligibility"]
        proofs = annotation.tasks["documents"]
        if reviewed:
            if not (eligibility.reviewed and eligibility.scope.complete and proofs.reviewed
                    and annotation.reviewer and annotation.reviewer.strip() and annotation.reviewed_at):
                raise ValueError(f"Incomplete human review: {identifier}")
            if datetime.fromisoformat(annotation.reviewed_at).utcoffset() is None:
                raise ValueError(f"Missing review timestamp offset: {identifier}")
        elif annotation.status != "draft" or any(task.reviewed or any(item.reviewed for item in task.items)
                                                 for task in annotation.tasks.values()):
            raise ValueError(f"Expected an unreviewed draft: {identifier}")

        content = dataset.resolve(entry.path).read_bytes()
        if digest(content) != entry.sha256:
            raise ValueError(f"PDF hash mismatch: {identifier}")
        with pymupdf.open(stream=content, filetype="pdf") as pdf:
            if len(pdf) != entry.page_count:
                raise ValueError(f"Page count mismatch: {identifier}")
            pages = [SimpleNamespace(number=page.number + 1, text=page.get_text()) for page in pdf]
        annotations.validate(annotation, entry, pages)
        items = eligibility.items + proofs.items
        if not eligibility.items or not proofs.items or len({item.id for item in items}) != len(items):
            raise ValueError(f"Missing items or duplicate identities: {identifier}")
        if any(not item.evidence for item in items):
            raise ValueError(f"Missing supporting quotation: {identifier}")

        raw_annotation = dataset.annotation_path(identifier, annotation.version).read_bytes()
        scope_path = PREPARATION / f"{identifier}-phase3d1.md"
        records[identifier] = {
            "source_sha256": entry.sha256, "page_count": entry.page_count, "split": entry.dataset_split,
            "annotation_version": annotation.version, "annotation_sha256": digest(raw_annotation),
            "reviewer": annotation.reviewer, "reviewed_at": annotation.reviewed_at,
            "worksheet_sha256": digest(scope_path.read_bytes()),
            "coverage": {name: annotations.completeness(annotation)[name] for name in ("eligibility", "documents")},
        }
    return {"lock_version": 1, "status": "reviewed" if reviewed else "pending_human_review",
            "release_freeze": freeze.RELEASE.name, "release_freeze_sha256": digest(release_bytes),
            "dataset_version": manifest.dataset_version, "manifest_sha256": digest(dataset.path.read_bytes()),
            "documents": records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "check-draft", "finalize", "verify"))
    parser.add_argument("--confirm-human-review", action="store_true")
    args = parser.parse_args()
    if args.action == "finalize" and not args.confirm_human_review:
        parser.error("Finalization requires explicit confirmation of independent human review.")
    try:
        reviewed = args.action in {"finalize", "verify"}
        current = snapshot(reviewed=reviewed)
        target = APPROVED if reviewed else PENDING
        if args.action in {"prepare", "finalize"}:
            with target.open("x", encoding="utf-8") as handle:
                json.dump(current, handle, indent=2)
                handle.write("\n")
        elif current != json.loads(target.read_bytes()):
            raise ValueError(f"Lock contents changed: {target.name}")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"{args.action}: {target.name} matches verified source and annotation metadata.")


if __name__ == "__main__":
    main()
