(() => {
  const { project: projectId, generation } = document.currentScript.dataset;
  if (!/^[1-9]\d*$/.test(projectId)) throw new Error('Missing GCW video project identity');
  const prefix = 'gcw_video_editor_' + projectId + ':';
  const keyForProject = key => /^(overlayStudioAutosave(?:Backup)?|overlayStudioProjectDirectory(?::.*)?)$/.test(key)
    ? prefix + key
    : key;

  const getItem = Storage.prototype.getItem;
  if (!generation || getItem.call(localStorage, prefix + 'generation') !== generation) {
    throw new Error('Inactive GCW video editor');
  }
  for (const method of ['getItem', 'setItem', 'removeItem']) {
    const original = Storage.prototype[method];
    Storage.prototype[method] = function (key, ...args) {
      const scopedKey = keyForProject(String(key));
      if (scopedKey !== key && method !== 'getItem'
          && getItem.call(this, prefix + 'generation') !== generation) return;
      return original.call(this, scopedKey, ...args);
    };
  }
  if (navigator.locks) {
    const request = navigator.locks.request.bind(navigator.locks);
    navigator.locks.request = (name, ...args) => request(
      name === 'overlay-studio-autosave' ? prefix + name : name,
      ...args,
    );
  }
  Object.defineProperty(window, 'gcwOverlayProjectId', { value: Number(projectId) });
})();
