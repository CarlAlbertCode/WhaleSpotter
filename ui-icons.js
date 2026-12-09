(() => {
  const paths={
    menu:'<path d="M5 7h14M5 12h14M5 17h14"/>',
    close:'<path d="m6 6 12 12M18 6 6 18"/>',
    plus:'<path d="M12 5v14M5 12h14"/>',
    minus:'<path d="M5 12h14"/>',
    next:'<path d="m9 5 7 7-7 7"/>',
    previous:'<path d="m15 5-7 7 7 7"/>',
    map:'<path d="m3 5 6-2 6 2 6-2v16l-6 2-6-2-6 2V5Zm6-2v16m6-14v16"/>',
    layers:'<path d="m12 3 10 5-10 5L2 8l10-5Zm-9 9 9 5 9-5M3 16l9 5 9-5"/>',
    boat:'<path d="M5 13V7h14v6M9 7V3h6v4M3 13l9-3 9 3-3 7H6l-3-7Z"/>',
    whale:'<path d="M12 12C9 5 5 7 2 4c0 6 3 10 8 10l2 6 2-6c5 0 8-4 8-10-3 3-7 1-10 8Z"/>',
    pin:'<path d="M19 10c0 5-7 11-7 11S5 15 5 10a7 7 0 1 1 14 0Z"/><circle cx="12" cy="10" r="2.5"/>',
    info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7h.01"/>',
    check:'<path d="m5 12 4 4L19 6"/>',
    clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    refresh:'<path d="M20 7v5h-5M4 17v-5h5M5.4 7a8 8 0 0 1 13-2L20 8M4 16l1.6 3a8 8 0 0 0 13-2"/>',
    compass:'<path d="m12 3 7 17-7-4-7 4 7-17Z"/>',
    waves:'<path d="M2 6c3-4 5 4 8 0s5 4 8 0 4 0 4 0M2 12c3-4 5 4 8 0s5 4 8 0 4 0 4 0M2 18c3-4 5 4 8 0s5 4 8 0 4 0 4 0"/>',
    activity:'<path d="M2 12h4l3-8 6 16 3-8h4"/>',
    fish:'<path d="M3 12c5-8 12-8 17 0-5 8-12 8-17 0Zm17 0 3-5v10l-3-5ZM14 10h.01"/>',
    tune:'<path d="M4 7h16M4 17h16"/><circle cx="8" cy="7" r="3" fill="currentColor" stroke="none"/><circle cx="16" cy="17" r="3" fill="currentColor" stroke="none"/>',
    download:'<path d="M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5"/>'
  };
  function svg(name){return '<svg class="ui-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">'+(paths[name]||paths.info)+'</svg>'}
  function apply(root=document){root.querySelectorAll('[data-icon]').forEach(node=>{node.innerHTML=svg(node.dataset.icon)})}
  window.WhaleIcons={svg,apply};
})();
