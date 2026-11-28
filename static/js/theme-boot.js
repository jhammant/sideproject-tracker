// Runs before first paint (plain script, not a module) so a remembered theme never flashes.
(function () {
  try {
    var t = localStorage.getItem('sp.theme');
    if (t === 'light' || t === 'dark') document.documentElement.setAttribute('data-theme', t);
  } catch (e) { /* storage blocked: follow the system */ }
})();
