"""Write-once annotation revisions and explicit reviews."""

from datetime import datetime, timezone

from evidence_validator import find_quote
from .dataset import atomic_json
from .schemas import Annotation, TaskTruth, TASKS


def load(dataset, entry):
    if entry.annotation_version is None:
        return None
    annotation = Annotation.model_validate_json(dataset.annotation_path(entry.document_id, entry.annotation_version).read_bytes())
    if (annotation.document_id, annotation.document_sha256, annotation.version, annotation.status, set(annotation.tasks)) != (
        entry.document_id, entry.sha256, entry.annotation_version, entry.annotation_status, set(entry.annotation_scope)
    ):
        raise ValueError(f"Annotation pointer mismatch for {entry.document_id}.")
    return annotation


def validate(annotation, entry, pages):
    if annotation.document_id != entry.document_id or annotation.document_sha256 != entry.sha256:
        raise ValueError("Annotation identity or source hash does not match the manifest.")
    texts = {page.number: page.text for page in pages}
    for name, task in annotation.tasks.items():
        if any(page not in texts for page in task.scope.pages):
            raise ValueError(f"Unknown scope page in {name}.")
        for item in task.items:
            if item.reviewed and name in {"eligibility", "amendments", "documents"} and item.state == "expected" and not item.evidence:
                raise ValueError(f"Reviewed item {item.id} requires source evidence.")
            for source in item.evidence:
                if source.page not in texts or not find_quote(source.quote, texts[source.page]):
                    raise ValueError(f"{item.id}: quotation does not occur on page {source.page}.")
            if task.scope.pages and item.evidence and not any(source.page in task.scope.pages for source in item.evidence):
                raise ValueError(f"{item.id}: no citation falls within the annotated pages.")
    return annotation


def template(entry):
    return Annotation(document_id=entry.document_id, document_sha256=entry.sha256,
                      version=(entry.annotation_version or 0) + 1, tasks={name: TaskTruth() for name in TASKS})


def publish(dataset, annotation):
    entry = dataset.document(annotation.document_id)
    if annotation.version != (entry.annotation_version or 0) + 1:
        raise ValueError("Publish the next annotation version. Existing versions are retained.")
    _, _, pages = dataset.verified_source(entry)
    validate(annotation, entry, pages)
    manifest = dataset.load()
    target = dataset.annotation_path(entry.document_id, annotation.version)
    atomic_json(target, annotation)
    updated = entry.model_copy(update={"annotation_version": annotation.version, "annotation_status": annotation.status,
                                       "annotation_scope": list(annotation.tasks)})
    dataset.save(manifest, [updated if item.document_id == entry.document_id else item for item in manifest.documents])
    return target


def review(dataset, identifier, reviewer, task_name=None, item_ids=()):
    if not reviewer.strip():
        raise ValueError("Enter a reviewer name.")
    entry = dataset.document(identifier)
    annotation = load(dataset, entry)
    if annotation is None:
        raise ValueError("Publish a draft before recording a review.")
    if item_ids and not task_name:
        raise ValueError("Individual review requires --task.")
    selected = [task_name] if task_name else list(annotation.tasks)
    if not selected or any(name not in annotation.tasks for name in selected):
        raise ValueError("Select a task present in the annotation.")
    data = annotation.model_dump()
    for name in selected:
        task = data["tasks"][name]
        if not task["items"] and not task["scope"]["complete"]:
            raise ValueError(f"{name} is an empty template. Annotate it before review.")
        if set(item_ids) - {item["id"] for item in task["items"]}:
            raise ValueError("One or more selected item IDs do not exist.")
        for item in task["items"]:
            if not item_ids or item["id"] in item_ids:
                item["reviewed"] = True
        # Criterion-level review does not attest exhaustive page/section coverage.
        if not item_ids:
            task["reviewed"] = True
    data.update(version=annotation.version + 1, reviewer=reviewer.strip(), reviewed_at=datetime.now(timezone.utc).isoformat(),
                status="reviewed" if all(task["reviewed"] for task in data["tasks"].values()) else "partially_reviewed")
    return publish(dataset, Annotation.model_validate(data))


def completeness(annotation):
    if annotation is None:
        return {}
    coverage = {}
    for name, task in annotation.tasks.items():
        fields = [answer for item in task.items for answer in item.attributes.values()]
        coverage[name] = {"scope": task.scope.model_dump(), "items": len(task.items),
                          "reviewed": sum(item.reviewed for item in task.items),
                          "unresolved": sum(item.state == "unresolved" for item in task.items),
                          "field_states": {state: sum(answer.state == state for answer in fields)
                                           for state in ("expected", "absent", "conflicting", "unresolved", "unannotated")},
                          "scope_reviewed": task.reviewed}
    return coverage
