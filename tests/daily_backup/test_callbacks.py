from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QUrl
from desktop.shell import DesktopWindow


class Signal:
    def connect(self, callback):self.callback=callback


class Request:
    DownloadState=SimpleNamespace(DownloadCompleted=1,DownloadCancelled=2,DownloadInterrupted=3)
    def __init__(self, page, operation):
        self._page=page;self.operation=operation;self.isFinishedChanged=Signal();self.stateChanged=Signal();self.cancelled=False
    def url(self):return QUrl('http://127.0.0.1:43210/settings/backup/create?desktop_output='+self.operation)
    def page(self):return self._page
    def downloadFileName(self):return 'backup.zip'
    def setDownloadDirectory(self, value):self.directory=value
    def setDownloadFileName(self, value):pass
    def cancel(self):self.cancelled=True
    def accept(self):pass
    def state(self):return 1


def window(tmp_path):
    page=SimpleNamespace(document_generation=0);messages=[];calls=[]
    w=SimpleNamespace(port=43210,mode='local',paths={'downloads':tmp_path,'root':tmp_path},manifest={'uuid':'fixture','epoch':'first'},_closing=False,_retiring_browser=None,_browser_generation=1,
        view=SimpleNamespace(page=lambda:page,url=lambda:QUrl('http://127.0.0.1:43210/settings/backup')),_backup_creating=True,
        backup_output_selection={'operation':'old','path':str(tmp_path/'output.zip')},
        backup_output_operation='old',backup_output_future=None,download_results=[],downloaded_files=[],
        statusBar=lambda:SimpleNamespace(showMessage=messages.append),
        backup_selection_executor=SimpleNamespace(submit=lambda *a: calls.append(a) or Future()),
        backup_output_timer=SimpleNamespace(start=lambda:None),
        _backup_feedback_ticket=1, _feedback=lambda ticket,message,severity='info':messages.append(message))
    return w,page,calls


def test_duplicate_request_cannot_claim_same_selection(tmp_path):
    w,page,calls=window(tmp_path)
    first=Request(page,'old');DesktopWindow._download(w,first)
    duplicate=Request(page,'old');DesktopWindow._download(w,duplicate)
    assert duplicate.cancelled and w.backup_output_selection is None
    first.stateChanged.callback(1)
    first.isFinishedChanged.callback()
    first.stateChanged.callback(1)
    assert len(calls)==1 and calls[0][2]['operation']=='old'


def test_stale_completion_cannot_consume_new_destination(tmp_path):
    w,page,calls=window(tmp_path)
    old=Request(page,'old');DesktopWindow._download(w,old)
    w.backup_output_operation='new'
    w.backup_output_selection={'operation':'new','path':str(tmp_path/'new.zip')}
    old.isFinishedChanged.callback()
    assert not calls and w._backup_creating
    assert w.backup_output_selection['operation']=='new'
    assert w.download_results[0]['state']=='unconfirmed_old_operation'


def test_wrong_page_and_old_operation_refused(tmp_path):
    w,page,calls=window(tmp_path)
    for request in (Request(object(),'old'),Request(page,'unknown')):
        DesktopWindow._download(w,request)
        assert request.cancelled
    assert w.backup_output_selection['operation']=='old' and not calls


def test_open_folder_is_explicit_local_only(tmp_path,monkeypatch):
    from desktop import shell
    calls=[]
    monkeypatch.setattr(shell.QDesktopServices,'openUrl',lambda url:calls.append(url.toLocalFile()) or True)
    w=SimpleNamespace(mode='server',last_backup_output=tmp_path/'saved.zip')
    DesktopWindow._open_backup_folder(w);assert not calls
    w.mode='local';DesktopWindow._open_backup_folder(w)
    assert [Path(path) for path in calls]==[tmp_path]


def test_qt_backup_chooser_close_defers_and_discards_selected_destination(tmp_path, monkeypatch):
    # A modal selection can return a real path even after a queued close.
    # Do not let that selection begin a backup before the deferred close.
    from desktop import shell, browser_lifetime
    from PySide6.QtGui import QCloseEvent
    chosen = str(tmp_path / 'backup.zip')
    scheduled, messages, submissions = [], [], []
    owner = SimpleNamespace(_browser_dialog_depth=0, _close_after_dialog=False,
        _close_complete=False, _close_active=False, _browser_operation_depth=0,
        _settings_action_busy=False, _retirement_wait_active=False,
        _backup_creating=False, _settings_generation=1,
        _active_outputs=lambda: [], _settings_ready=lambda kind: True,
        _documents_folder=lambda: tmp_path, _begin_feedback=lambda kind: 1,
        _feedback=lambda *args: messages.append(args),
        open_backup_folder=SimpleNamespace(hide=lambda: None),
        settings_buttons={'create_backup': SimpleNamespace(setFocus=lambda *_: None)},
        statusBar=lambda: SimpleNamespace(showMessage=messages.append),
        view=SimpleNamespace(page=lambda: SimpleNamespace(
            runJavaScript=lambda *args: submissions.append(args))),
        close=lambda: scheduled.append('closed'))
    owner._choose_backup_destination = lambda: DesktopWindow._choose_backup_destination(owner)
    monkeypatch.setattr(browser_lifetime.QTimer, 'singleShot',
        lambda delay, callback: scheduled.append((delay, callback)))
    def choose(*args, **kwargs):
        assert owner._browser_dialog_depth == 1 and owner._backup_creating
        event = QCloseEvent()
        DesktopWindow.closeEvent(owner, event)
        assert not event.isAccepted()
        assert owner._close_after_dialog and not scheduled
        return chosen, ''
    monkeypatch.setattr(shell.QFileDialog, 'getSaveFileName', choose)
    DesktopWindow._create_settings_backup(owner)
    assert not owner._backup_creating and not owner._close_after_dialog
    assert owner._browser_dialog_depth == 0 and not submissions
    assert not (tmp_path / 'backup.zip').exists()
    assert 'canceled; no backup requested' in messages[-1][1]
    assert len(scheduled) == 1 and scheduled[0][0] == 0
    scheduled[0][1]()
    assert scheduled[-1] == 'closed'
