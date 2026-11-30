(function () {
  var LOGOS = {
    light: 'https://talkk.ai/images/talkk-logo.png',
    dark:  'https://talkk.ai/images/talkk-logo-white.png',
  };
  var ICONS = { light: '🌙', dark: '☀️' };
  var NAV_LINKS = [
    { href: '/dial',       label: 'Call Manager', minRole: 'operator' },
    { href: '/agents',     label: 'Assistants',   minRole: 'viewer'   },
    { href: '/skills',     label: 'Skills',       minRole: 'viewer'   },
    { href: '/telephony',  label: 'Telephony',    minRole: 'operator' },
    { href: '/reports',    label: 'Reports',      minRole: 'viewer'   },
    { href: '/traces',     label: 'Traces',       minRole: 'viewer'   },
    { href: '/governance', label: 'Governance',   minRole: 'viewer'   },
    { href: '/users',      label: 'Users',        minRole: 'admin'    },
    { href: '/check.html', label: 'Health',       minRole: 'viewer'   },
    { href: '/guide',      label: 'Guide',        minRole: 'viewer'   },
  ];

  var path = window.location.pathname;

  function applyTheme(t) {
    var logo = document.getElementById('navLogo');
    var btn  = document.getElementById('themeBtn');
    if (logo) logo.src = LOGOS[t];
    if (btn)  btn.textContent = ICONS[t];
  }

  window.toggleTheme = function () {
    var next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    localStorage.setItem('talkk-theme', next);
    applyTheme(next);
  };

  var t = document.documentElement.getAttribute('data-theme') || 'light';

  var linksHtml = NAV_LINKS.map(function (l) {
    var base = l.href.replace('.html', '');
    var active = (path === l.href || path === base) ? ' class="active"' : '';
    return '        <a href="' + l.href + '"' + active + ' data-min-role="' + l.minRole + '">' + l.label + '</a>';
  }).join('\n');

  var navHtml = '<nav>\n'
    + '  <a href="/"><img id="navLogo" src="' + LOGOS[t] + '" alt="talkk.ai" /></a>\n'
    + '  <div class="nav-right">\n'
    + '    <div class="nav-links">\n'
    + linksHtml + '\n'
    + '    </div>\n'
    + '    <button class="theme-btn" id="themeBtn" onclick="toggleTheme()">' + ICONS[t] + '</button>\n'
    + '    <button class="logout-btn" id="logoutBtn" onclick="window._authLogout && window._authLogout()" title="Sign out">Sign out</button>\n'
    + '  </div>\n'
    + '</nav>';

  var script = document.currentScript;
  var nav = document.createElement('div');
  nav.innerHTML = navHtml;
  script.parentNode.insertBefore(nav.firstChild, script);

  document.addEventListener('DOMContentLoaded', function () {
    applyTheme(document.documentElement.getAttribute('data-theme') || 'light');
  });
})();
