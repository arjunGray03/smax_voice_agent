(function () {
  var footer = document.createElement('footer');
  footer.textContent = '© ' + new Date().getFullYear() + ' talkk.ai';
  document.currentScript.parentNode.insertBefore(footer, document.currentScript);
})();
