class ThumbnailSelection {
  constructor() {
    this.keys = new Set();
    this.anchor = null;
  }

  toggle(key, checked, extend, group, orderedKeys) {
    const start = extend && this.anchor?.group === group
      ? orderedKeys.indexOf(this.anchor.key) : -1;
    const end = orderedKeys.indexOf(key);
    if (end < 0) return;
    const range = start < 0 ? [key]
      : orderedKeys.slice(Math.min(start, end), Math.max(start, end) + 1);
    for (const member of range) {
      if (checked) this.keys.add(member);
      else this.keys.delete(member);
    }
    this.anchor = {group, key};
  }

  select(keys) {
    for (const key of keys) this.keys.add(key);
    this.anchor = null;
  }

  retain(keys) {
    const visible = new Set(keys);
    for (const key of this.keys) {
      if (!visible.has(key)) this.keys.delete(key);
    }
    if (this.anchor && !visible.has(this.anchor.key)) this.anchor = null;
  }

  clear() {
    this.keys.clear();
    this.anchor = null;
  }
}

class ThumbnailVisibility {
  constructor(hideFlagged = false) {
    this.hideAll = false;
    this.hideFlagged = hideFlagged;
    this.overrides = new Map();
  }

  concealed(key, flagged) {
    return this.overrides.get(key) ?? (this.hideAll || (this.hideFlagged && flagged));
  }

  set(keys, concealed) {
    for (const key of keys) this.overrides.set(key, concealed);
  }

  toggleAll() {
    this.hideAll = !this.hideAll;
    if (!this.hideAll) this.hideFlagged = false;
    this.overrides.clear();
  }

  toggleFlagged(frames) {
    this.hideFlagged = !this.hideFlagged;
    for (const {key, flagged} of frames) {
      if (flagged) this.overrides.delete(key);
    }
  }
}
