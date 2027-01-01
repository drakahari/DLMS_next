(() => {
  // Give keyboard users a route past the repeated navigation. A fragment alone
  // scrolls in some browsers without actually moving keyboard focus.
  // Ordinary saved quiz pages predate these semantic attributes. Upgrade
  // only their known shell in the browser, without rewriting stored HTML.
  const quizShell = document.querySelector('#quizWrapper.blur-wrapper');
  if (quizShell && quizShell.querySelector('#modeSelect') && quizShell.querySelector('#quiz')) {
    if (!document.documentElement.lang) document.documentElement.lang = 'en';
    if (!document.querySelector('main, [role="main"]')) quizShell.setAttribute('role', 'main');
    quizShell.querySelectorAll('.mode-logo-slot img.mode-badge:not([alt]), .active-logo-slot img.mode-badge:not([alt])')
      .forEach(logo => logo.alt = '');
  }
  const main = document.querySelector('main, [role="main"]');
  if (main && !document.querySelector('.dlms-skip-link')) {
    if (!main.id) {
      let id = 'dlms-main-content';
      for (let suffix = 2; document.getElementById(id); suffix++) id = `dlms-main-content-${suffix}`;
      main.id = id;
    }
    if (!main.hasAttribute('tabindex')) main.tabIndex = -1;
    const skip = document.createElement('a');
    skip.className = 'dlms-skip-link';
    skip.href = `#${main.id}`;
    skip.textContent = 'Skip to main content';
    skip.addEventListener('click', event => {
      event.preventDefault();
      document.querySelector('.dashboard-sidebar.open')?.classList.remove('open');
      main.focus({preventScroll: true});
      main.scrollIntoView({block: 'start'});
    });
    // A quiz recovered directly into a paused Exam must not expose this link.
    if (main === quizShell && document.body.classList.contains('blurred')) skip.inert = true;
    document.body.prepend(skip);
  }

  const readCookie = (name) => {
    const prefix = `${name}=`;
    const match = document.cookie.split(';').map(value => value.trim()).find(value => value.startsWith(prefix));
    return match ? decodeURIComponent(match.slice(prefix.length)) : '';
  };
  const currentCsrfToken = () => {
    const token = readCookie('dlms_csrf_token');
    window.dlmsCsrfToken = token;
    return token;
  };
  const unsafeMethods = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);
  const isSameOrigin = (value) => {
    try { return new URL(value || window.location.href, window.location.href).origin === window.location.origin; }
    catch (_error) { return false; }
  };
  const protectForm = (form) => {
    const csrfToken = currentCsrfToken();
    const method = (form.getAttribute('method') || 'GET').toUpperCase();
    if (!csrfToken || !unsafeMethods.has(method) || !isSameOrigin(form.getAttribute('action'))) return form;
    let field = form.querySelector('input[name="csrf_token"]');
    if (!field) {
      field = document.createElement('input');
      field.type = 'hidden';
      field.name = 'csrf_token';
      form.appendChild(field);
    }
    field.value = csrfToken;
    return form;
  };
  currentCsrfToken();
  window.dlmsProtectForm = protectForm;
  document.querySelectorAll('form').forEach(protectForm);

  // Keep existing request behavior while adding the CSRF token only to qualifying local requests.
  const originalFetch = window.fetch.bind(window);
  window.fetch = (input, init = {}) => {
    const csrfToken = currentCsrfToken();
    const requestUrl = typeof input === 'string' || input instanceof URL ? input : input.url;
    const method = String(init.method || (input instanceof Request ? input.method : 'GET')).toUpperCase();
    if (!csrfToken || !unsafeMethods.has(method) || !isSameOrigin(requestUrl)) return originalFetch(input, init);
    const headers = new Headers(init.headers || (input instanceof Request ? input.headers : undefined));
    if (!headers.has('X-CSRFToken')) headers.set('X-CSRFToken', csrfToken);
    return originalFetch(input, {...init, headers});
  };

  let csrfRenewal = null;
  window.dlmsRefreshCsrfToken = () => {
    if (!csrfRenewal) {
      csrfRenewal = window.fetch('/api/csrf-token', {
        cache: 'no-store', credentials: 'same-origin',
        headers: {'X-DLMS-CSRF-Refresh': '1'}
      }).then(async response => {
        const data = await response.json();
        if (!response.ok || typeof data.csrf_token !== 'string' || !data.csrf_token || !currentCsrfToken()) {
          throw new Error('Security verification could not be renewed.');
        }
      }).finally(() => { csrfRenewal = null; });
    }
    return csrfRenewal;
  };

  const portalConfigPromise = fetch('/config/portal.json', {cache:'no-store'})
    .then(response => response.ok ? response.json() : null)
    .catch(() => null);

  // A held Local correction fences writes even before opening its quiz.
  // The protected backend supplies the exact retained quiz link; never build
  // a destination out of browser storage, an unverified ID, or source content.
  portalConfigPromise.then(config => {
    if (config?.desktop_local_managed !== true || (location.pathname !== '/' && location.pathname !== '/library')) return;
    fetch('/_desktop/request/context', {headers:{'X-DLMS-Recovery-Client':'1'},cache:'no-store'})
      .then(response => response.ok ? response.json() : null).then(capability => {
        if (capability?.study_question_edit !== true || !capability.pending_study_edit?.count) return;
        const notice=document.createElement('section');
        notice.id='desktopPendingStudyEditNotice'; notice.className='study-learning-save-status';
        notice.setAttribute('role','status');
        const text=document.createElement('p');
        text.textContent='A Local Study correction needs confirmation before other changes can be saved. Its original request is retained.';
        notice.append(text);
        const path=capability.pending_study_edit.url;
        if (typeof path==='string' && /^\/quizzes\/[A-Za-z0-9_.-]+\.html$/.test(path)) {
          const link=document.createElement('a');link.href=path;link.textContent='Open saved quiz to resolve the correction';
          notice.append(link);
        } else {
          text.textContent+=' Open any current quiz to check the retained correction, or inspect profile recovery evidence if no quiz is available.';
          if (location.pathname !== '/library') {
            const link=document.createElement('a');link.href='/library';link.textContent='Open Quiz Library';notice.append(link);
          }
        }
        (document.querySelector('main') || document.body).prepend(notice);
      }).catch(()=>{/* Fail closed at the native request fence; do not invent a destination. */});
  });


  const makePresenceToken = () => {
    if (window.crypto?.randomUUID) return `page_${window.crypto.randomUUID().replaceAll('-', '_')}`;
    const random = Math.random().toString(36).slice(2);
    return `page_${Date.now().toString(36)}_${random}_${random}`;
  };
  const browserPresenceToken = makePresenceToken();
  let browserPresenceEnabled = false;
  let browserPresenceTimer = null;
  let browserPresencePageActive = true;
  let browserPresenceEpoch = 0;
  const reportBrowserPresence = async (eventName = 'present') => {
    const epoch = browserPresenceEpoch;
    const active = () => browserPresenceEnabled && browserPresencePageActive && epoch === browserPresenceEpoch;
    if (!browserPresenceEnabled || (eventName === 'present' && !active())) return false;
    const options = {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({token: browserPresenceToken, event: eventName}),
      keepalive: eventName === 'closed'
    };
    try {
      const response = await fetch('/api/browser-presence', options);
      // A pagehide is best-effort only; never renew for a close or retry an
      // earlier heartbeat after the page has closed or entered a new lifetime.
      if (eventName !== 'present' || response.status !== 400 || !active()) return response.ok;
      const rejection = await response.clone().json().catch(() => ({}));
      if (rejection.code !== 'csrf_failed' || !active()) return false;
      await window.dlmsRefreshCsrfToken();
      if (!active()) return false;
      // CSRFProtect rejected before the handler; send the exact heartbeat
      // once, with the current cookie supplied by the same-origin fetch wrapper.
      return (await fetch('/api/browser-presence', options)).ok;
    } catch (_error) { return false; }
  };
  const startBrowserPresence = () => {
    if (!browserPresenceEnabled || !browserPresencePageActive) return;
    browserPresenceEpoch += 1;
    if (browserPresenceTimer !== null) clearInterval(browserPresenceTimer);
    reportBrowserPresence();
    browserPresenceTimer = window.setInterval(reportBrowserPresence, 30000);
  };
  const stopBrowserPresence = () => {
    browserPresencePageActive = false;
    browserPresenceEpoch += 1;
    if (browserPresenceTimer !== null) clearInterval(browserPresenceTimer);
    browserPresenceTimer = null;
    reportBrowserPresence('closed');
  };
  window.dlmsBrowserPresence = {
    get enabled() { return browserPresenceEnabled; },
    token: browserPresenceToken,
    heartbeat: () => reportBrowserPresence()
  };
  window.addEventListener('pagehide', stopBrowserPresence);
  window.addEventListener('pageshow', () => { browserPresencePageActive = true; startBrowserPresence(); });
  portalConfigPromise.then(config => {
    browserPresenceEnabled = config?.automatic_browser_shutdown_enabled === true && config?.desktop_local_managed !== true;
    if (browserPresenceEnabled) startBrowserPresence();
  });

  const sidebar = document.querySelector('.dashboard-sidebar');
  if (!sidebar) return;

  const applyShutdownAvailability = (config) => {
    if (config?.manual_shutdown_available !== false) return;
    const shutdownButton = sidebar.querySelector('.dashboard-shutdown');
    if (!shutdownButton) return;
    const explanationId = 'dashboardShutdownUnavailable';
    shutdownButton.disabled = true;
    shutdownButton.setAttribute('aria-disabled', 'true');
    shutdownButton.setAttribute('aria-describedby', explanationId);
    const label = shutdownButton.querySelector('span:last-child');
    if (label) label.textContent = 'Shutdown unavailable';
    let explanation = document.getElementById(explanationId);
    if (!explanation) {
      explanation = document.createElement('p');
      explanation.id = explanationId;
      explanation.className = 'dashboard-shutdown-unavailable';
      explanation.setAttribute('role', 'status');
      // Protected Local uses the native lifecycle, not the LAN host's process controls.
      explanation.textContent = config.desktop_local_managed === true
        ? 'Desktop Local manages DLMS. Close the Desktop app or switch to Server mode to stop the local backend.'
        : 'DLMS is running in LAN/server mode. Stop the DLMS process or service from the host computer.';
      shutdownButton.after(explanation);
    }
  };
  portalConfigPromise.then(applyShutdownAvailability);

  const path = window.location.pathname || '/';
  const params = new URLSearchParams(window.location.search || '');
  const medicalBuilder = path === '/study-packs/ai-builder' && params.get('from') === 'medical';
  const itBuilder = path === '/study-packs/ai-builder' && params.get('from') === 'it';
  const otherBuilder = path === '/study-packs/ai-builder' && params.get('from') === 'other';
  const otherStudies = path === '/study-packs' && params.get('domain_group') === 'other';

  const isActive = (key) => {
    if (key === 'dashboard') return path === '/';
    if (key === 'library') return path === '/library' || path.startsWith('/edit_quiz') || path.startsWith('/quiz/') || path.startsWith('/quiz-composer');
    if (key === 'build') return path === '/upload' || path === '/paste' || path === '/create_short_quiz' || path === '/matching_bank_import' || path.startsWith('/pdf-import');
    if (key === 'study') return path.startsWith('/study-packs') && !medicalBuilder && !itBuilder && !otherBuilder && !otherStudies;
    if (key === 'it') return path === '/it' || path.startsWith('/it/') || itBuilder;
    if (key === 'law') return path === '/law' || path.startsWith('/law/');
    if (key === 'medical') return path === '/medical' || path.startsWith('/medical/') || medicalBuilder;
    if (key === 'other') return otherStudies || otherBuilder;
    if (key === 'certifications') return path.startsWith('/certifications');
    if (key === 'history') return path === '/history' || path.startsWith('/review');
    if (key === 'analytics') return path === '/dashboard';
    if (key === 'marked') return path === '/marked-questions';
    if (key === 'learning') return path === '/learning-intelligence' || path === '/learning-profile' || path === '/review-schedule' || path === '/learning-diagnostics' || path.startsWith('/exam-plans');
    if (key === 'anki') return path === '/anki' || path.startsWith('/anki/');
    if (key === 'settings') return path === '/settings' || path.startsWith('/settings/') || path === '/admin/maintenance';
    if (key === 'content') return path === '/content-packs' || path.startsWith('/content-packs/');
    if (key === 'image') return path === '/admin/image-editor' || path.startsWith('/admin/image-editor/') || path.startsWith('/admin/hotspots');
    if (key === 'help') return path === '/help' || path.startsWith('/help/') || path.startsWith('/regex-help') || path.endsWith('help.html');
    return false;
  };

  const buildOpen = isActive('build');
  const learningOpen = isActive('learning');
  const ankiOpen = isActive('anki');
  const isActiveParent = (key) => (
    (key === 'build' && buildOpen) ||
    (key === 'learning' && learningOpen) ||
    (key === 'anki' && ankiOpen && path !== '/anki') ||
    (key === 'certifications' && path.startsWith('/certifications/training'))
  );
  const iconMarkup = (icon, cssClass) => `<svg class="dlms-icon ${cssClass}" aria-hidden="true" focusable="false"><use href="/static/icons.svg#${icon}"></use></svg>`;
  const item = (key, href, icon, label) => {
    const active = isActive(key);
    const current = active && !isActiveParent(key);
    const context = active && isActiveParent(key);
    return `<a class="dashboard-nav-item${active ? ' active' : ''}${context ? ' nav-context' : ''}" data-nav-key="${key}" href="${href}"${current ? ' aria-current="page"' : ''}>${iconMarkup(icon, 'dashboard-nav-icon')}<span>${label}</span></a>`;
  };
  const sub = (href, icon, label, active=false) => `<a class="dashboard-nav-subitem${active ? ' active' : ''}" href="${href}"${active ? ' aria-current="page"' : ''}>${iconMarkup(icon, 'dashboard-nav-subicon')}<span>${label}</span></a>`;
  const primarySection = (label) => `<div class="dashboard-nav-section-label dashboard-nav-primary-section-label"><span>${label}</span></div>`;
  const defaultStudyAreaVisibility = {it: true, law: true, medical: true, other: true};
  const studyAreaVisibilityCacheKey = 'dlms.studyAreaVisibility.v1';
  const normalizeStudyAreaVisibility = (value) => {
    const configured = value && typeof value === 'object' && !Array.isArray(value) ? value : {};
    return Object.fromEntries(Object.keys(defaultStudyAreaVisibility).map(key => [
      key,
      typeof configured[key] === 'boolean' ? configured[key] : true
    ]));
  };
  const readCachedStudyAreaVisibility = () => {
    try {
      const cached = JSON.parse(localStorage.getItem(studyAreaVisibilityCacheKey) || 'null');
      if (!cached || typeof cached !== 'object' || Array.isArray(cached)) return null;
      if (!Object.keys(defaultStudyAreaVisibility).every(key => typeof cached[key] === 'boolean')) return null;
      return normalizeStudyAreaVisibility(cached);
    } catch (_error) {
      return null;
    }
  };
  const cacheStudyAreaVisibility = (visibility) => {
    try {
      localStorage.setItem(studyAreaVisibilityCacheKey, JSON.stringify(visibility));
    } catch (_error) {
      // Private browsing and locked-down local storage must not affect navigation.
    }
  };
  const applyStudyAreaVisibility = (visibility) => {
    const normalized = normalizeStudyAreaVisibility(visibility);
    Object.entries(normalized).forEach(([key, visible]) => {
      const navItem = sidebar.querySelector(`.dashboard-nav-normalized [data-nav-key="${key}"]`);
      if (navItem) navItem.hidden = !visible;
    });
  };

  const certificationNavigation = () => `<div class="dashboard-nav-group" data-certification-navigation hidden style="display:none">${item('certifications','/certifications','star','My Certifications')}${path.startsWith('/certifications') ? `<div class="dashboard-nav-submenu normalized-open">${sub('/certifications/training','branch','Training library',path.startsWith('/certifications/training'))}</div>` : ''}</div>`;
  const mountNavigation = (studyAreaVisibility) => {
    // Learning Intelligence pages ship with this exact canonical sidebar
    // because their content is otherwise ready to paint before this shared
    // script can replace the one-link template seed. Keep that stable DOM.
    const canonicalSeed = sidebar.querySelector(':scope > .dashboard-nav-normalized[data-navigation-seed="canonical"]');
    if (canonicalSeed) {
      if (!canonicalSeed.querySelector('[data-certification-navigation]')) canonicalSeed.insertAdjacentHTML('beforeend',certificationNavigation());
      if (!canonicalSeed.querySelector('a[href="/exam-plans"]')) {
        canonicalSeed.querySelector('a[href="/learning-profile"]')?.insertAdjacentHTML('beforebegin', sub('/exam-plans','branch','Exam Plans', false));
      }
      if (!canonicalSeed.querySelector('a[href="/marked-questions"]')) {
        canonicalSeed.querySelector('a[href="/anki"]')?.closest('.dashboard-nav-group')
          ?.insertAdjacentHTML('beforebegin', item('marked','/marked-questions','star','Marked questions'));
      }
      applyStudyAreaVisibility(studyAreaVisibility);
      return;
    }

    const primary = document.createElement('nav');
    primary.className = 'dashboard-nav dashboard-nav-normalized';
    primary.setAttribute('aria-label', 'Primary navigation');
    primary.innerHTML = [
      item('dashboard','/','home','Dashboard'),
      item('library','/library','library','Quiz Library'),
      `<div class="dashboard-nav-group">${item('build','/upload','build','Build Quiz')}${buildOpen ? `<div class="dashboard-nav-submenu normalized-open">${sub('/upload','branch','Quiz Builder', path === '/upload' || path === '/paste' || path === '/create_short_quiz' || path === '/matching_bank_import')}${sub('/pdf-import','branch','PDF & Image Import', path.startsWith('/pdf-import'))}</div>` : ''}</div>`,
      primarySection('Study'),
      item('study','/study-packs','study','Study Packs'),
      // IT and Medical landing pages already present their genuinely distinct
      // matching/image/builder workflows as cards. Keep the global sidebar
      // concise instead of duplicating those destinations in expandable menus.
      item('it','/it','it','IT Study'),
      item('law','/law','law','Law Study'),
      item('medical','/medical','medical','Medical Study'),
      item('other','/study-packs?domain_group=other','other','Other Studies'),
      primarySection('Progress & tools'),
      certificationNavigation(),
      item('history','/history','history','Exam History'),
      item('analytics','/dashboard','analytics','Analytics'),
      `<div class="dashboard-nav-group">${item('learning','/learning-intelligence','learning','Learning Intelligence')}${learningOpen ? `<div class="dashboard-nav-submenu normalized-open">${sub('/learning-intelligence','branch','Topic Intelligence', path === '/learning-intelligence')}${sub('/exam-plans','branch','Exam Plans', path.startsWith('/exam-plans'))}${sub('/learning-profile','branch','Learning Profile', path === '/learning-profile')}${sub('/review-schedule','branch','Review Schedule', path === '/review-schedule')}${sub('/learning-diagnostics','branch','Diagnostics', path === '/learning-diagnostics')}</div>` : ''}</div>`,
      item('marked','/marked-questions','star','Marked questions'),
      `<div class="dashboard-nav-group">${item('anki','/anki','anki','Anki Tools')}${ankiOpen ? `<div class="dashboard-nav-submenu normalized-open">${sub('/anki/custom','branch','Custom Deck & Printable Cards', path === '/anki/custom')}${sub('/anki/law','branch','Law Study Anki', path === '/anki/law')}</div>` : ''}</div>`
    ].join('');

    const section = document.createElement('div');
    section.className = 'dashboard-nav-section-label';
    section.innerHTML = '<span>System</span>';

    const system = document.createElement('nav');
    system.className = 'dashboard-nav dashboard-nav-system dashboard-nav-normalized';
    system.setAttribute('aria-label', 'System navigation');
    system.innerHTML = [
      item('settings','/settings','settings','Settings'),
      item('content','/content-packs','content','Content Packs'),
      item('image','/admin/image-editor','image','Image Study Editor'),
      item('help','/help','help','Help')
    ].join('');

    const oldNavs = Array.from(sidebar.querySelectorAll(':scope > nav.dashboard-nav'));
    const oldLabels = Array.from(sidebar.querySelectorAll(':scope > .dashboard-nav-section-label'));
    const anchor = oldNavs[0] || oldLabels[0] || sidebar.querySelector('.dashboard-shutdown') || sidebar.querySelector('.dashboard-sidebar-version');
    if (!anchor) return;
    anchor.before(primary, section, system);
    oldNavs.forEach(el => el.remove());
    oldLabels.forEach(el => el.remove());
    applyStudyAreaVisibility(studyAreaVisibility);
  };

  const initialStudyAreaVisibility = readCachedStudyAreaVisibility() || defaultStudyAreaVisibility;
  mountNavigation(initialStudyAreaVisibility);

  const menuButtons = Array.from(document.querySelectorAll('.dashboard-menu-button'));
  const syncMenuState = () => {
    const open = sidebar.classList.contains('open');
    menuButtons.forEach(button => button.setAttribute('aria-expanded', String(open)));
  };
  const syncMenuStateAfterEvent = () => setTimeout(syncMenuState, 0);

  document.querySelector('[data-settings-menu]')?.addEventListener('click', () => {
    sidebar.classList.toggle('open');
  });
  menuButtons.forEach(button => button.addEventListener('click', event => {
    syncMenuStateAfterEvent();
    if (event.detail === 0) {
      setTimeout(() => {
        if (sidebar.classList.contains('open')) {
          sidebar.querySelector('a[href], button:not(:disabled), select')?.focus();
        }
      }, 0);
    }
  }));
  document.addEventListener('click', syncMenuStateAfterEvent);
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || !sidebar.classList.contains('open')) return;
    sidebar.classList.remove('open');
    syncMenuState();
    menuButtons[0]?.focus();
  });
  syncMenuState();

  // Native focus scrolling can leave a partly visible control at the edge.
  // Keep its full target and focus ring inside Ethereal's mobile drawer.
  sidebar.addEventListener('focusin', event => {
    if (sidebar.dataset.theme !== 'ethereal' || !window.matchMedia('(max-width: 820px)').matches) return;
    const target = event.target;
    requestAnimationFrame(() => {
      if (document.activeElement !== target) return;
      const control = target.getBoundingClientRect();
      const drawer = sidebar.getBoundingClientRect();
      if (control.bottom > drawer.bottom - 8) sidebar.scrollTop += control.bottom - drawer.bottom + 8;
      else if (control.top < drawer.top + 8) sidebar.scrollTop -= drawer.top + 8 - control.top;
    });
  });

  // The Learning Intelligence parent and Topic Intelligence lead to the
  // same landing page. Once already there, do not reload the page merely for
  // a repeated parent click; the section stays expanded while it is current.
  sidebar.addEventListener('click', event => {
    const learningParent = event.target.closest('.dashboard-nav-item[data-nav-key="learning"]');
    if (!learningParent || path !== '/learning-intelligence' || event.defaultPrevented) return;
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
  });

  // Quick theme chooser. Settings > Appearance remains the authoritative
  // place to manage appearance; this compact control is only a convenience.
  const themeQuick = document.createElement('div');
  themeQuick.className = 'dashboard-theme-quick';
  themeQuick.hidden = true;
  themeQuick.innerHTML = `<label for="dlmsQuickTheme">Theme</label><select id="dlmsQuickTheme" aria-label="DLMS theme" disabled></select>`;
  const themeAnchor = sidebar.querySelector('.dashboard-sidebar-version');
  if (themeAnchor) themeAnchor.before(themeQuick); else sidebar.appendChild(themeQuick);
  const navigationCustomize = document.createElement('a');
  navigationCustomize.className = 'dashboard-navigation-customize';
  navigationCustomize.href = '/settings/layout#study-areas';
  navigationCustomize.textContent = 'Customize navigation';
  themeQuick.after(navigationCustomize);
  const themeSelect = themeQuick.querySelector('select');
  portalConfigPromise.then(cfg => {
    // Scope optional sidebar presentation without changing the canonical menu.
    sidebar.dataset.theme = cfg?.theme || '';
    for (const group of cfg?.theme_groups || []) {
      const optgroup = document.createElement('optgroup');
      optgroup.label = group.label;
      for (const item of group.options) optgroup.appendChild(new Option(item.name, item.id));
      themeSelect.appendChild(optgroup);
    }
    if (themeSelect.options.length) {
      themeSelect.value = cfg.theme;
      themeSelect.dataset.previous = themeSelect.value;
      themeSelect.disabled = false;
    } else {
      themeSelect.appendChild(new Option('Themes unavailable', ''));
      const appearanceLink = document.createElement('a');
      appearanceLink.href = '/settings/appearance';
      appearanceLink.textContent = 'Open Appearance settings';
      themeQuick.appendChild(appearanceLink);
    }
    document.querySelectorAll('[data-certification-navigation]').forEach(node => { const shown=cfg?.show_certifications !== false;node.hidden=!shown;node.style.display=shown?'':'none'; });
    const visibility = normalizeStudyAreaVisibility(cfg?.study_area_visibility);
    applyStudyAreaVisibility(visibility);
    cacheStudyAreaVisibility(visibility);
  }).finally(() => { themeQuick.hidden = false; });
  // The Paste Questions form can hold a draft that is not yet saved. Compare
  // its current controls to their markup defaults without storing draft values.
  const pasteDraft = document.querySelector('form.build-workspace[action="/preview_paste"]');
  const pasteFields = 'input[type="text"], input[type="number"], input[type="checkbox"], input[type="file"], textarea';
  // A retry page renders retained unsaved input as its markup defaults.
  const retainedPasteDraft = pasteDraft && document.getElementById('pasteRetryHeading');
  let lastPasteField = null;
  pasteDraft?.addEventListener('focus', event => {
    if (event.target.matches(pasteFields)) lastPasteField = event.target;
  }, true);
  const changedPasteFields = () => Array.from(pasteDraft?.querySelectorAll(pasteFields) || []).filter(field => {
    if (field.disabled) return false;
    if (field.type === 'file') return Boolean(field.files.length);
    if (field.type === 'checkbox') return field.checked !== field.defaultChecked;
    return field.validity.badInput || field.value !== field.defaultValue;
  });
  themeSelect.addEventListener('change', async () => {
    const previous = themeSelect.dataset.previous || '';
    if (themeSelect.value === previous) return;
    const edits = changedPasteFields();
    if ((retainedPasteDraft || edits.length) && !window.confirm('Changing the theme reloads this page and discards unsaved quiz edits. Change theme and discard edits?')) {
      themeSelect.value = previous;
      // On narrow screens the open drawer would cover the restored control.
      if (window.matchMedia('(max-width: 820px)').matches) {
        sidebar.classList.remove('open');
        syncMenuState();
      }
      const remembered = lastPasteField?.isConnected && !lastPasteField.disabled;
      const resume = remembered ? lastPasteField : (edits.find(field => field.name === 'quiz_text') ||
        edits[0] || pasteDraft.querySelector('[name="quiz_text"]'));
      resume?.focus();
      return;
    }
    themeSelect.disabled = true;
    try {
      const response = await fetch('/api/theme', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({theme:themeSelect.value})});
      if (!response.ok) throw new Error('Theme update failed');
      // The retry page is a POST response; never resubmit it to change appearance.
      if (retainedPasteDraft) window.location.replace('/paste');
      else window.location.reload();
    } catch (error) {
      if (previous) themeSelect.value = previous;
      themeSelect.disabled = false;
      alert('DLMS could not change the theme.');
    }
  });
  themeSelect.addEventListener('focus', () => { themeSelect.dataset.previous = themeSelect.value; });

  // Help screenshots open inside DLMS instead of forcing a new browser tab.
  const helpShots = Array.from(document.querySelectorAll('.help-shot img'));
  if (helpShots.length) {
    const modal = document.createElement('div');
    modal.className = 'help-lightbox';
    modal.hidden = true;
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-label', 'Help screenshot viewer');
    modal.innerHTML = `
      <div class="help-lightbox-backdrop" data-help-lightbox-close></div>
      <div class="help-lightbox-dialog" role="document">
        <button class="help-lightbox-close" type="button" aria-label="Close image viewer" data-help-lightbox-close>×</button>
        <img class="help-lightbox-image" alt="">
        <div class="help-lightbox-caption"></div>
      </div>`;
    document.body.appendChild(modal);

    const modalImage = modal.querySelector('.help-lightbox-image');
    const modalCaption = modal.querySelector('.help-lightbox-caption');
    const closeButton = modal.querySelector('.help-lightbox-close');
    let previousFocus = null;

    const closeLightbox = () => {
      if (modal.hidden) return;
      modal.hidden = true;
      document.body.classList.remove('help-lightbox-open');
      modalImage.removeAttribute('src');
      if (previousFocus && typeof previousFocus.focus === 'function') previousFocus.focus();
      previousFocus = null;
    };

    const openLightbox = (img) => {
      const link = img.closest('a');
      const src = link?.getAttribute('href') || img.currentSrc || img.src;
      if (!src) return;
      previousFocus = document.activeElement;
      modalImage.src = src;
      modalImage.alt = img.alt || 'Help screenshot';
      modalCaption.textContent = img.closest('figure')?.querySelector('figcaption')?.textContent?.replace(/\s*[—-]\s*click the image to open it full size\.?\s*$/i, '') || img.alt || '';
      modal.hidden = false;
      document.body.classList.add('help-lightbox-open');
      closeButton.focus();
    };

    helpShots.forEach(img => {
      const link = img.closest('a');
      if (!link) return;
      link.removeAttribute('target');
      link.removeAttribute('rel');
      link.setAttribute('aria-label', `${img.alt || 'Help screenshot'} — open enlarged view`);
      link.addEventListener('click', event => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        openLightbox(img);
      });
    });

    modal.querySelectorAll('[data-help-lightbox-close]').forEach(el => el.addEventListener('click', closeLightbox));
    document.addEventListener('keydown', event => {
      if (modal.hidden) return;
      if (event.key === 'Escape') closeLightbox();
      if (event.key === 'Tab') {
        event.preventDefault();
        closeButton.focus();
      }
    });
  }
})();
