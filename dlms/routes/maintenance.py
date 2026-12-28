"""Backup, restore, destructive-data, and System Tools routes."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any

from flask import Blueprint, current_app, jsonify, redirect, render_template, request
from dlms.services.storage_health import is_low_space_error, LOW_SPACE_MESSAGE, storage_snapshot
from dlms.persistence.profile_snapshot import ProfileBusyError, BUSY_MESSAGE
from dlms.services.backups import BackupRestoreLimitError, BACKUP_RESTORE_LIMIT_MESSAGE, SnapshotConsistencyError
from dlms.services.restore import DataRootOwnershipError, RestoreFutureSchemaError
from dlms.services.legacy_identity_repair import RepairBackupError, RepairConflict


Dependency = Callable[..., Any]


@dataclass(frozen=True)
class MaintenanceRouteDependencies:
    """Configured application services required by administrative routes."""

    backup_upload_max_bytes: Dependency
    upload_multipart_overhead_bytes: Dependency
    create_backup: Dependency
    send_backup_file: Dependency
    make_restore_token: Dependency
    restore_staging_dir: Dependency
    create_backup_restore_stage: Dependency
    stage_backup: Dependency
    discard_restore_stage: Dependency
    restore_operation_lock: Any
    cancel_validated_restore_stage: Dependency
    complete_staged_restore: Dependency
    restore_error: Dependency
    safety_backup_name: Dependency
    recent_backups: Dependency
    app_data_dir: Dependency
    run_quiz_library_reset: Dependency
    run_learning_intelligence_reset: Dependency
    run_source_content_reset: Dependency
    run_app_settings_reset: Dependency
    run_full_data_reset: Dependency
    run_legacy_wipe: Dependency
    destructive_operation_error: Dependency
    remove_all_runtime_data: Dependency
    schedule_post_removal_shutdown: Dependency
    print_message: Dependency
    preview_legacy_question_identities: Dependency
    apply_legacy_question_identities: Dependency


def _bind_dependencies(view_func, dependencies):
    @wraps(view_func)
    def bound_view(**view_args):
        return view_func(dependencies, **view_args)

    return bound_view


def admin_maintenance(_dependencies):
    return render_template("admin/maintenance.html")


def _legacy_identity_result(operation, *args):
    if operation is None:
        return jsonify(status="error", error="Question identity repair is unavailable."), 409
    try:
        response = jsonify(status="ok", **operation(*args))
        response.headers["Cache-Control"] = "no-store"
        return response
    except (RepairConflict, ProfileBusyError) as exc:
        return jsonify(status="error", error=str(exc)), 409
    except DataRootOwnershipError:
        return jsonify(status="error", error="DLMS could not verify ownership of this data folder. No repair was started."), 409
    except RepairBackupError:
        current_app.logger.exception("Could not verify the pre-repair question identity backup")
        return jsonify(status="error", error="DLMS could not create and verify the safety backup. No question identities were changed."), 500
    except Exception:
        current_app.logger.exception("Question identity repair could not finish")
        return jsonify(status="error", error="DLMS could not confirm the repair. Check the current preview and keep any safety backup before retrying."), 500


def preview_legacy_question_identities(dependencies):
    return _legacy_identity_result(dependencies.preview_legacy_question_identities)


def apply_legacy_question_identities(dependencies):
    payload = request.get_json(silent=True)
    if (not isinstance(payload, dict) or set(payload) != {"confirmation", "plan_token"}
            or payload["confirmation"] != "repair-legacy-question-identities"
            or not isinstance(payload["plan_token"], str) or not 1 <= len(payload["plan_token"]) <= 512):
        return jsonify(status="error", error="Preview the eligible questions and confirm the exact repair before applying."), 400
    return _legacy_identity_result(dependencies.apply_legacy_question_identities, payload["plan_token"])


def _run_reset(dependencies, reset_callable, *, log_label, operation):
    try:
        backup_name = reset_callable()
        return jsonify(status="ok", backup=backup_name)
    except Exception as exc:
        dependencies.print_message(log_label, exc)
        message, status = dependencies.destructive_operation_error(exc, operation)
        return jsonify(status="error", error=message), status


def reset_quiz_library(dependencies):
    return _run_reset(
        dependencies,
        dependencies.run_quiz_library_reset,
        log_label="[RESET QUIZ LIBRARY ERROR]",
        operation="Quiz-library reset",
    )


def reset_learning_intelligence(dependencies):
    return _run_reset(
        dependencies,
        dependencies.run_learning_intelligence_reset,
        log_label="[RESET LEARNING INTELLIGENCE ERROR]",
        operation="Learning Intelligence reset",
    )


def reset_source_content(dependencies):
    return _run_reset(
        dependencies,
        dependencies.run_source_content_reset,
        log_label="[RESET SOURCE CONTENT ERROR]",
        operation="Source-content reset",
    )


def reset_app_settings(dependencies):
    return _run_reset(
        dependencies,
        dependencies.run_app_settings_reset,
        log_label="[RESET SETTINGS ERROR]",
        operation="Settings reset",
    )


def reset_all_data(dependencies):
    return _run_reset(
        dependencies,
        dependencies.run_full_data_reset,
        log_label="[RESET ALL DATA ERROR]",
        operation="Full-data reset",
    )


# Require an exact confirmation before removing the profile. A successful response does not imply that the application executable was removed.
def remove_all_dlms_data(dependencies):
    payload = request.get_json(silent=True) or {}
    confirmation = str(payload.get("confirmation") or "").strip()
    if confirmation != "REMOVE DLMS DATA":
        return jsonify(
            status="error",
            error="Type REMOVE DLMS DATA exactly to confirm permanent removal.",
        ), 400

    try:
        removed_path = dependencies.remove_all_runtime_data()
    except Exception as exc:
        dependencies.print_message("[REMOVE ALL DLMS DATA ERROR]", exc)
        message, status = dependencies.destructive_operation_error(
            exc, "Permanent DLMS data removal"
        )
        return jsonify(status="error", error=message), status

    dependencies.schedule_post_removal_shutdown(removed_path)
    return jsonify(
        status="ok", removed_path=removed_path, executable_removed=False
    )


def wipe_database(dependencies):
    return _run_reset(
        dependencies,
        dependencies.run_legacy_wipe,
        log_label="[LEGACY WIPE ERROR]",
        operation="Database wipe",
    )


def settings_create_backup(dependencies):
    try:
        path, _manifest = dependencies.create_backup("manual")
        return dependencies.send_backup_file(path)
    except Exception as exc:
        dependencies.print_message("[BACKUP ERROR]", exc)
        return render_template(
            "settings/backup-failed.html",
            error=(
                BUSY_MESSAGE if isinstance(exc, ProfileBusyError) else
                str(exc) if isinstance(exc, SnapshotConsistencyError) else
                BACKUP_RESTORE_LIMIT_MESSAGE if isinstance(exc, BackupRestoreLimitError) else
                LOW_SPACE_MESSAGE if is_low_space_error(exc) else
                "DLMS could not create the backup. Check available disk space and "
                "data-folder access, then retry. Keep any existing backups."
            ),
        ), 500


# Validate the uploaded backup in staging and show its summary before accepting any live-data restore.
def settings_stage_restore(dependencies):
    upload = request.files.get("backup_file")
    if not upload or not upload.filename:
        return redirect("/settings/backup?restore_error=no-file")
    if not upload.filename.lower().endswith(".zip"):
        return redirect("/settings/backup?restore_error=not-zip")
    upload_limit = (
        dependencies.backup_upload_max_bytes()
        + dependencies.upload_multipart_overhead_bytes()
    )
    if request.content_length and request.content_length > upload_limit:
        return "Backup request exceeds the supported restore upload limit.", 413

    token = dependencies.make_restore_token()
    stage_dir = dependencies.restore_staging_dir(token)
    own_stage = False
    try:
        dependencies.create_backup_restore_stage(stage_dir)
        own_stage = True
        report, semantic_result = dependencies.stage_backup(
            upload, token, stage_dir=stage_dir
        )
    except Exception as exc:
        if own_stage:
            try:
                dependencies.discard_restore_stage(stage_dir)
            except OSError:
                dependencies.print_message("[RESTORE STAGING CLEANUP ERROR] Could not remove the failed private stage")
        low_space = is_low_space_error(exc)
        dependencies.print_message(
            f"[RESTORE VALIDATION ERROR] {type(exc).__name__}: {exc}"
        )
        return render_template(
            "settings/restore-validation-failed.html",
            error=(
                str(exc) if isinstance(exc, SnapshotConsistencyError) else
                "DLMS could not prepare the restore because there was not enough disk space. "
                "Free space on the data and temporary-file drives, then prepare a new restore from your backup ZIP. "
                "Keep your backups and recovery files." if low_space else
                "This backup reports a newer DLMS database format than this version can restore. "
                "Open it with the DLMS version that created it or a newer compatible version. "
                "If you are rolling back, use a backup made before the upgrade."
                if isinstance(exc, RestoreFutureSchemaError) else
                "The backup failed validation and was not accepted. Select an intact "
                "DLMS backup ZIP or copy it again from its original location."
            ),
            **({"storage_limited": True} if low_space else {}),
        ), 409 if low_space else 400

    manifest = report["manifest"]
    summary = (
        manifest.get("summary")
        if isinstance(manifest.get("summary"), dict)
        else {}
    )
    return render_template(
        "settings/restore-confirm.html",
        manifest=manifest,
        report=report,
        semantic_validation=semantic_result,
        summary=summary,
        token=token,
    )


def settings_cancel_restore(dependencies, token):
    with dependencies.restore_operation_lock:
        try:
            result = dependencies.cancel_validated_restore_stage(token)
        except ValueError:
            return "Invalid restore cancellation request", 400
        except Exception as exc:
            dependencies.print_message(
                "[RESTORE STAGING CLEANUP ERROR] Could not cancel restore stage: "
                f"{type(exc).__name__}: {exc}"
            )
            return "Could not cancel the staged restore", 500

    if result == "unrecognized":
        return "Restore staging is not available", 404
    if result == "recovery":
        return "Restore recovery is in progress or requires recovery", 409
    return redirect("/settings/backup?restore_cancelled=1")


# Serialize live-profile replacements while the restore service validates and applies the staged snapshot.
def settings_confirm_restore(dependencies, token):
    with dependencies.restore_operation_lock:
        try:
            result = dependencies.complete_staged_restore(token)
            return render_template(
                "settings/restore-complete.html",
                safety_name=dependencies.safety_backup_name(result["safety_path"]),
                cleanup_pending=result["cleanup_pending"],
            )
        except Exception as exc:
            dependencies.print_message("[RESTORE ERROR]", exc)
            public_error, status = dependencies.restore_error(exc)
            outcome = getattr(exc, "outcome", None)
            return render_template(
                "settings/restore-failed.html", error=public_error,
                **({"outcome": outcome} if outcome else {}),
            ), status


def settings_data_legacy_redirect(_dependencies):
    return redirect("/settings/backup")


def settings_backup_page(dependencies):
    return render_template(
        "settings/backup.html", recent_backups=dependencies.recent_backups(),
        storage=storage_snapshot(dependencies.app_data_dir()) if request.args.get("storage") == "1" else None,
    )


def settings_reset_legacy_redirect(_dependencies):
    return redirect("/settings/reset-remove")


def settings_reset_remove_page(dependencies):
    return render_template(
        "settings/reset-remove.html", app_data_dir=dependencies.app_data_dir()
    )


def create_maintenance_blueprint(dependencies):
    blueprint = Blueprint("maintenance", __name__)
    rules = (
        ("/api/maintenance/legacy-question-identities/preview",
         "preview_legacy_question_identities", preview_legacy_question_identities, ["GET"]),
        ("/api/maintenance/legacy-question-identities/apply",
         "apply_legacy_question_identities", apply_legacy_question_identities, ["POST"]),
        (
            "/admin/maintenance",
            "admin_maintenance",
            admin_maintenance,
            ["GET"],
        ),
        (
            "/api/reset_quiz_library",
            "reset_quiz_library",
            reset_quiz_library,
            ["POST"],
        ),
        (
            "/api/reset_learning_intelligence",
            "reset_learning_intelligence",
            reset_learning_intelligence,
            ["POST"],
        ),
        (
            "/api/reset_source_content",
            "reset_source_content",
            reset_source_content,
            ["POST"],
        ),
        (
            "/api/reset_app_settings",
            "reset_app_settings",
            reset_app_settings,
            ["POST"],
        ),
        (
            "/api/reset_all_data",
            "reset_all_data",
            reset_all_data,
            ["POST"],
        ),
        (
            "/api/remove_all_dlms_data",
            "remove_all_dlms_data",
            remove_all_dlms_data,
            ["POST"],
        ),
        (
            "/api/wipe_database",
            "wipe_database",
            wipe_database,
            ["POST"],
        ),
        (
            "/settings/backup/create",
            "settings_create_backup",
            settings_create_backup,
            ["POST"],
        ),
        (
            "/settings/data/backup/create",
            "settings_create_backup",
            settings_create_backup,
            ["POST"],
        ),
        (
            "/settings/backup/restore/stage",
            "settings_stage_restore",
            settings_stage_restore,
            ["POST"],
        ),
        (
            "/settings/data/restore/stage",
            "settings_stage_restore",
            settings_stage_restore,
            ["POST"],
        ),
        (
            "/settings/backup/restore/cancel/<token>",
            "settings_cancel_restore",
            settings_cancel_restore,
            ["POST"],
        ),
        (
            "/settings/data/restore/cancel/<token>",
            "settings_cancel_restore",
            settings_cancel_restore,
            ["POST"],
        ),
        (
            "/settings/backup/restore/confirm/<token>",
            "settings_confirm_restore",
            settings_confirm_restore,
            ["POST"],
        ),
        (
            "/settings/data/restore/confirm/<token>",
            "settings_confirm_restore",
            settings_confirm_restore,
            ["POST"],
        ),
        (
            "/settings/data",
            "settings_data_legacy_redirect",
            settings_data_legacy_redirect,
            ["GET"],
        ),
        (
            "/settings/backup",
            "settings_backup_page",
            settings_backup_page,
            ["GET"],
        ),
        (
            "/settings/reset",
            "settings_reset_legacy_redirect",
            settings_reset_legacy_redirect,
            ["GET"],
        ),
        (
            "/settings/reset-remove",
            "settings_reset_remove_page",
            settings_reset_remove_page,
            ["GET"],
        ),
    )
    bound_views = {}
    for rule, endpoint, view_func, methods in rules:
        bound_view = bound_views.setdefault(
            endpoint, _bind_dependencies(view_func, dependencies)
        )
        blueprint.add_url_rule(
            rule,
            endpoint=endpoint,
            view_func=bound_view,
            methods=methods,
        )
    return blueprint
