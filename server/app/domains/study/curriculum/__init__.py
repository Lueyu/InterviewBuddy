"""Curriculum study domain: deterministic Markdown section slicing and idempotent lesson import."""
from __future__ import annotations

from app.domains.study.curriculum.importer import (
    CurriculumCardIn,
    CurriculumImportBatchIn,
    CurriculumLessonIn,
    PersonalNotesPatchIn,
    import_curriculum_items,
    list_curriculum_lessons,
    update_personal_notes,
)
from app.domains.study.curriculum.sections import (
    build_toc_outline,
    extract_sections,
    slice_section_by_id,
)

__all__ = [
    "CurriculumCardIn",
    "CurriculumImportBatchIn",
    "CurriculumLessonIn",
    "PersonalNotesPatchIn",
    "build_toc_outline",
    "extract_sections",
    "import_curriculum_items",
    "list_curriculum_lessons",
    "slice_section_by_id",
    "update_personal_notes",
]
