(() => {
  const nav = document.querySelector('.site-nav');
  const workbench = document.querySelector('.analysis-workbench');
  if (!nav || !workbench) return;
  const update = () => {
    const height = Math.ceil(nav.getBoundingClientRect().height);
    if (!height) return;
    workbench.style.setProperty('--analysis-nav-height', `${height}px`);
    document.body.style.paddingTop = `${height}px`;
  };
  update();
  if (window.ResizeObserver) new ResizeObserver(update).observe(nav);
  window.addEventListener('resize', update);
})();
