const key = 'cn.maintenance.inventory.draft.v1';

function valuesOf(form) {
  const values = {};
  for (const field of form.querySelectorAll('input[name],textarea[name],select[name]')) {
    if (field.type !== 'radio' || field.checked) values[field.name] = field.value;
  }
  return values;
}

export class EditorDraft {
  begin(form, context) {
    this.form = form;
    this.context = context;
    this.original = JSON.stringify(valuesOf(form));
    this.message('');
  }

  message(text) {
    if (this.form) this.form.querySelector('[data-draft-message]').textContent = text;
  }

  get dirty() {
    return this.form && this.original !== JSON.stringify(valuesOf(this.form));
  }

  capture(committing = false) {
    if (!this.form) return;
    try {
      if (this.dirty) localStorage.setItem(key, JSON.stringify({
        ...this.context, values: valuesOf(this.form), committing,
      }));
      else localStorage.removeItem(key);
    } catch {
      this.message('本机暂时无法保存草稿，请保持页面打开，或复制已输入的内容。');
    }
  }

  read() {
    const raw = localStorage.getItem(key);
    if (!raw) return null;
    try {
      const draft = JSON.parse(raw);
      if (draft && ['device','point','custom'].includes(draft.kind) && draft.values && typeof draft.values === 'object') return draft;
    } catch { /* Keep the saved ledger accessible even if a draft cannot be read. */ }
    return {invalid:true, values:{}};
  }

  apply(values) {
    for (const name of Object.keys(valuesOf(this.form))) {
      const field = this.form.elements.namedItem(name);
      if (typeof values[name] === 'string') field.value = values[name];
    }
    this.message('已恢复上次未保存的编辑。');
  }

  finish() {
    this.form = null;
    this.context = null;
    localStorage.removeItem(key);
  }
}
