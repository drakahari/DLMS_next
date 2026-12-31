# 16. Settings and Runtime

DLMS settings let you adapt the interface and a few optional workflows without
changing your quizzes or completed study activity. Open **Settings** from the
main navigation, then choose a category. Each category saves independently, so
saving an Appearance change does not silently replace your Parsing or External
AI preferences.

This chapter distinguishes Desktop Local/Server connections from browser-based
Local use and intentional LAN/server hosting. Those choices determine the active
dataset, who can reach it, and which application close/shutdown controls apply.

## Choose a settings area

| Settings area | Use it to |
| --- | --- |
| **Appearance** | Choose a theme, change the Dashboard title, or use a background image. |
| **Layout & navigation** | Independently choose dashboard panels/shortcuts and configurable sidebar study areas; set certification visibility/count/sort. |
| **AI Integration** | Configure optional External AI helper buttons, provider destinations, and prompt templates. |
| **Parsing** | Control optional confidence and text-cleanup tools used during quiz preparation. |
| **Application Lifecycle** | Allow an eligible local DLMS process to stop after all DLMS browser pages close. |
| **Backup & Restore** | Create a portable recovery snapshot or stage a validated restore. |
| **Reset & Remove** | Clear or reset a deliberately selected part of DLMS, or permanently remove its data. |
| **System Tools** | Run occasional page repair or open the advanced Image Study Editor. |

The last three areas can affect substantial amounts of data. Read
[Maintenance, Backup, and Data Management](17-maintenance-backup-and-data-management.md)
before using them.

## Change the appearance

Open **Settings → Appearance** to change presentation without changing study
content. DLMS provides **26 manually selectable themes**, grouped as DLMS,
Omarchy · Light and Omarchy · Dark in the selector. The DLMS group preserves
Light, Dark, Purple & Gold, Maroon & Gold and the existing adapted Ethereal.
In **Help → Settings → Appearance**, the compact theme reference comes from the
authoritative [registry](../../dlms/themes.py), so names and light/dark
classification stay current.

The theme applies throughout DLMS. It changes colors and surfaces, not grades,
question behavior, or learning data. **Purple & Gold** is the default on a new
installation. Ethereal is optional.

![Appearance settings with the Color theme selector and readability guidance](../../static/help_assets/settings-appearance-theme.webp)

*Choose a theme in the grouped selector, then Save Appearance.
Purple & Gold remains the default; Omarchy installation is not required.*

Ethereal pairs midnight-blue surfaces with peach text and lavender accents.
Reading and form text use system sans-serif fonts; headings and counters use
local monospace fonts. A bright lavender selection keeps highlighted text clear
in questions and form fields. It uses offline web styling and local fonts with
no Omarchy dependency. Cross-platform acceptance for 3.3.0 remains pending in the
[release review checklist](../releases/3.3.0-RELEASE-CHECKLIST.md). Use the sidebar Theme selector
for a quick change, or save it here. The selection persists across restarts.

You can also change the title shown on the Dashboard. The title cannot be
blank. A custom background is optional; leaving the file chooser empty keeps
the current background. For a readable result, use a landscape JPG or PNG at
least 1600×900 pixels and preferably smaller than 3–4 MB.

Choose **Save Appearance** to apply all changes on that page. Other connected
browsers use the saved host settings when their pages refresh.

## Simplify the navigation

Use **Settings → Layout & navigation** for independent sidebar and dashboard
choices. IT, Law and Medical share a row with separate checkboxes; Other Studies
is sidebar-only. **Hide from both** edits the form, then **Save layout & navigation**
persists it. **Restore dashboard defaults** and **Restore sidebar defaults** apply
immediately, each to its own scope; respond to the unsaved-edit confirmation.
Visibility never deletes content or changes Learning Scope.

Beside **Show My Certifications**, choose **Number to show** (All or Custom), a
positive whole **Custom count**, and **Sort order**. Save to persist ordinary
changes. The feature switch hides both its dashboard trophy case and sidebar
entries, including Training library; the separate dashboard panel choice affects
only the trophy case. Neither deletes records or changes saved count/sort choices.
**Display options** on the Dashboard opens the right Settings section. A limited
card grid retains **View all**; Settings is accessible with every panel hidden.


## Configure optional External AI helpers

**Settings → AI Integration** controls how DLMS prepares and hands off selected
prompts to an external conversational AI. These settings do not add an AI
provider inside DLMS and do not store provider credentials.

The page lets you:

- show or hide AI explanation buttons while reviewing missed questions;
- automatically copy a prepared explanation prompt before opening a provider;
- choose ChatGPT, Claude, Gemini, or a Local / Custom URL destination;
- edit the missed-question explanation prompt;
- edit the general Study Pack prompt and its Medical safety addendum; and
- edit the Law Study prompt.

A custom destination must be a complete `http://` or `https://` address for an
external AI service. DLMS rejects an address that points back to its own local
pages. Choosing a provider merely controls the external destination that DLMS
opens; you still decide what material to paste or upload there.

The prompt-template reset buttons restore text in the form. Choose **Save AI
Settings** to keep those restored defaults. Keep each displayed placeholder in
a customized template if you still want DLMS to insert that information.

For the actual copy/paste and archive workflows, see
[External AI Workflows](12-external-ai-workflows.md).

## Configure text parsing tools

**Settings → Parsing** controls optional pasted-text preparation tools. Saving
these settings affects future previews; it does not rewrite published quizzes
or change Learning Intelligence. For a complete example, see
[Create from pasted text](04-creating-and-importing-content.md#create-from-pasted-text).

| Setting | Default | What it controls |
| --- | --- | --- |
| **Enable Confidence Analysis on Preview** | On | Shows structural-format checks for question blocks, choice labels and explicit answer markers. This is not factual accuracy, answer correctness, learner mastery or Learning Intelligence. |
| **Enable Regex Replace Engine** | Off | Shows and enables **manual** `REGEX => REPLACEMENT` rules in pasted-text cleanup. It does not gate built-in presets or literal line removal. |
| **Enable Invisible Character & BOM Cleanup** | Off | Removes BOM, zero-width space, zero-width non-joiner, zero-width joiner and word-joiner characters during paste preview; also reduces excessive blank lines. It is not a general Unicode repair tool. |
| **Enable “Show Invisible Characters” Debug Tool** | On | Makes the preview's Show / Hide Invisible Characters tool available. Visualization reveals selected hidden characters, spaces and newlines; it does not change the source. |

These are the defaults when no saved preference overrides them. The core parser
also strips a **leading BOM** independently of the broader automatic-cleanup
setting. Text-file import uses that parser directly and bypasses paste-preview
cleanup.

The paste form offers three distinct kinds of cleanup:

- **Remove Unwanted Lines:** case-insensitive literal matching; removes the whole
  line containing the entered text.
- **Built-in presets:** number-prefix removal, PDF / Microsoft wrapping, and
  header/footer removal. Each runs independently, even with manual regex off.
  Leave presets unchecked when unnecessary. Keep meaningful question numbering:
  removing it can merge questions.
- **Manual regex replacement:** advanced pattern-based changes, available only
  when the Regex Replace Engine is enabled. Inspect the cleaned source carefully.

Preview is a source-transformation check, not the final parsed question
collection. **Yes, Build My Quiz** proceeds to parsing and publication; verify
the resulting question count and answer keys afterward.

## Desktop Local and Server

The compact mode control shows **Local** or **Server: [name]**. The window title
identifies the active Local profile or Server; the control's details show the
full Server origin. In Local, open the mode menu, choose **Configure Server…**,
enter the exact root URL and a visible name, then select the configured Server.
Root-mounted HTTP/HTTPS deployments are supported; credentials, extra paths and
cross-origin redirects are not accepted. HTTPS is recommended. Private HTTP
requires an explicit warning/opt-in for that exact origin; neither a private IP
nor a Tailscale subnet router encrypts every HTTP hop or supplies application
login protection.

Local and each Server origin use separate browser storage. Switching does not
copy, merge or synchronize quizzes, history, settings or pending actions. Save
or resolve Local work first; pending saves, downloads and managed operations can
refuse switching. Server switching/close warnings do not establish that a remote
save succeeded. Check that server's History when uncertain. Desktop remembers
the last explicit mode; an unavailable Server shows a connection error with an
explicit return to Local, not silent fallback.

Server Settings belongs to the displayed deployment. Its backup/reset actions
affect **server data**, not the Local Desktop profile. Return to Local for
Desktop-managed **Backup & Restore** and **Reset & Remove**. Local Settings
identifies the affected profile, retains recovery evidence and checks pending
work. See [Maintenance](17-maintenance-backup-and-data-management.md).

Close the Desktop window normally or switch to Server mode to stop its Local
backend. Protected Desktop Local does not use the web **Shutdown DLMS** action. Follow
pending-save/transition warnings. In Server mode, **Keep open** is the default
when remote save state cannot be verified; closing does not delete results
already saved on the server. Reopen the same profile with its launcher. The
visible **Application Lifecycle** browser-presence setting is not a replacement
for Desktop's native close/save guards; the grace-period instructions below
describe browser-based DLMS only.

## Understand how browser-based DLMS is running

The browser is DLMS's interface, but the DLMS application process runs on the
host computer. Opening or closing one browser page is therefore not the same as
starting or stopping the application.

### Browser-based Local mode

Normal DLMS use is loopback-only, usually at
`http://127.0.0.1:9001/`. Only the host computer can reach that address. A
packaged launch normally opens the default browser after DLMS is ready, though
automatic browser opening can be disabled or unavailable in a headless
session. If DLMS is running but no page opened, you can enter the local address
yourself.

Use **Shutdown DLMS** when you want to stop a local desktop instance
immediately.

### LAN/server mode

LAN/server mode is an explicit launch mode that binds DLMS to a non-loopback
network address. Other devices on the same reachable network can then open the
host computer's DLMS address and work with the same single-user server data.

DLMS does not provide account authentication or TLS for this mode. Use it only
on a trusted, appropriately firewalled local network. Do not expose the DLMS
port directly to the public Internet.

In LAN/server mode:

- in-app and browser/API shutdown are unavailable;
- automatic browser-presence shutdown is unavailable;
- closing client browser windows does not stop DLMS; and
- the process or service must be stopped from the host computer—for example,
  from the terminal, service manager, or process manager that started it.

The runtime mode comes from how the host starts and binds DLMS, not from the
network address of an individual browser. A browser on the host computer does
not turn a LAN/server launch back into local desktop mode.

![Application Lifecycle settings in LAN server mode with browser-presence shutdown disabled and host shutdown guidance](images/UM-25-lan-server-lifecycle.png)

## Use browser-presence shutdown in browser-based Local mode

**Settings → Application Lifecycle** provides an optional convenience for
eligible local desktop use. When enabled, open DLMS pages report that they are
present. After the last DLMS page closes, the local process may stop after a
grace period of about five minutes. Reopening a DLMS page during that grace
period cancels the pending automatic shutdown.

The feature checks whether any DLMS page remains open. It does not measure
typing, clicking, scrolling, inactivity, or quiz progress. It also does not
save an unfinished quiz; quiz recovery follows the browser-local behavior
described in [Taking Quizzes](06-taking-quizzes.md#resume-an-interrupted-quiz).

The control is disabled in LAN/server mode. A saved preference may still be
shown there, but it has no effect until DLMS is launched in eligible
loopback-only mode again.

## Know what is shared between browsers

Saved Settings are part of the DLMS data on the host. Another client connected
to the same LAN/server instance sees those settings after loading or refreshing
the relevant pages. A tab that is already open may need a refresh before a new
title, theme, or navigation choice appears.

Interrupted quiz checkpoints are different: a **This browser** Resume item
belongs to that browser profile. Two clients can therefore share the same
saved settings, Quiz Library, History, and completed learning activity while
showing different unfinished sessions. See
[History, Results, and Progress](09-history-results-and-progress.md#shared-history-and-local-recovery)
for the practical distinction.

## Return settings to their defaults

**Reset Application Settings** is under **Settings → Reset & Remove**, not on
the ordinary settings forms. It resets the complete saved portal configuration,
including appearance, navigation visibility, parsing options, External AI
settings, the browser-presence preference, and Quiz Library folder
configuration. It also removes the custom background.

It preserves quizzes, questions, completed History, Study Packs, Content Packs,
PDF & Image Import banks, Law Study content, and backup archives. Folder values
already assigned to quizzes remain with those quizzes, but empty custom-folder
definitions and hidden-folder settings are reset. DLMS creates a safety backup
before performing this reset.

Because its scope is broader than one settings page, use the narrow category
form when you only want to change one preference. The reset procedure and
other data-removal choices are covered in
[Maintenance, Backup, and Data Management](17-maintenance-backup-and-data-management.md#reset-application-settings).
