(function () {
  var ROLE_ORDER = { viewer: 0, operator: 1, admin: 2 };

  if (window.location.pathname === '/login') return;

  fetch('/api/auth/me', { credentials: 'include' })
    .then(function (r) {
      if (r.status === 401) {
        window.location.href = '/login?next=' + encodeURIComponent(window.location.pathname);
        return null;
      }
      return r.json();
    })
    .then(function (user) {
      if (!user) return;
      var userLevel = ROLE_ORDER[user.role] || 0;

      document.querySelectorAll('[data-min-role]').forEach(function (el) {
        var minLevel = ROLE_ORDER[el.getAttribute('data-min-role')] || 0;
        if (userLevel < minLevel) el.style.display = 'none';
      });

      window._authUser = user;
      window._authLogout = function () {
        fetch('/api/auth/logout', { method: 'POST', credentials: 'include' })
          .finally(function () { window.location.href = '/login'; });
      };
    })
    .catch(function () {
      window.location.href = '/login?next=' + encodeURIComponent(window.location.pathname);
    });
})();
