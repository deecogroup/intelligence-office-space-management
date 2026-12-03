"""Data import (#79). Behind staff sign-in: the signed-in user is the actor on every change."""

from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import Response

from deeco.core.database import SessionDep
from deeco.core.exceptions import BusinessRuleError
from deeco.core.tenancy import TenantIdDep
from deeco.modules.imports import service
from deeco.modules.imports.schemas import ImportKind, ImportReport
from deeco.modules.platform.auth import StaffUserDep
from deeco.shared.spreadsheet import MAX_BYTES, WorkbookError, parse_edits

router = APIRouter(prefix="/imports", tags=["imports"])

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_FILE = File(description="The workbook (.xlsx)")
_EDITS = Form(
    description='Cells corrected on the check screen, as JSON: [{"sheet", "row", "column", '
    '"value"}]. They are written into the file before it is read; the file itself is not kept.'
)


@router.post("")
def run_import(
    file: Annotated[UploadFile, _FILE],
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    dry_run: bool = True,
    kind: ImportKind | None = None,
    edits: Annotated[str | None, _EDITS] = None,
) -> ImportReport:
    """Check the workbook (or, with `kind`, its sheet of that kind) and report per row; with
    `dry_run=false`, also save every good row. A dry run is the default."""
    # One byte over the limit is enough for the reader to refuse the file.
    content = file.file.read(MAX_BYTES + 1)
    try:
        corrected = parse_edits(edits)
    except WorkbookError as exc:
        return ImportReport(dry_run=dry_run, kind=kind, errors=[str(exc)])
    return service.run_import(
        session, tenant_id, content, kind=kind, dry_run=dry_run, actor=user.id, edits=corrected
    )


@router.post("/report")
def download_report(
    file: Annotated[UploadFile, _FILE],
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    kind: ImportKind | None = None,
    edits: Annotated[str | None, _EDITS] = None,
) -> Response:
    """The same file back, with the corrected cells and a Status and a Messages column on
    each checked sheet. The file is checked again (nothing is kept between calls); nothing
    is saved."""
    content = file.file.read(MAX_BYTES + 1)
    try:
        corrected = parse_edits(edits)
    except WorkbookError as exc:
        raise BusinessRuleError(str(exc)) from exc
    data = service.report_workbook(session, tenant_id, content, kind=kind, edits=corrected)
    name = f"{Path(file.filename or 'import').stem} - checked.xlsx"
    disposition = f"attachment; filename=\"import-checked.xlsx\"; filename*=UTF-8''{quote(name)}"
    return Response(data, media_type=_XLSX, headers={"Content-Disposition": disposition})
