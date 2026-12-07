const RcApi = {
  token: localStorage.getItem('rc_token') || '',
  setToken(t) {
    this.token = t || '';
    if (t) localStorage.setItem('rc_token', t);
    else localStorage.removeItem('rc_token');
  },
  headers() {
    return this.token ? { 'X-Token': this.token } : {};
  },
  async json(url, opts = {}) {
    const res = await fetch(url, {
      ...opts,
      headers: { 'Content-Type': 'application/json', ...this.headers(), ...(opts.headers || {}) },
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || data.detail || res.statusText);
    return data;
  },
  login(username, password) {
    return this.json('/api/login', { method: 'POST', body: JSON.stringify({ username, password }) });
  },
  metrics() { return this.json('/api/metrics/summary'); },
  jobs(status) {
    const q = status ? `?status=${encodeURIComponent(status)}` : '';
    return this.json('/api/jobs' + q);
  },
  jobDetail(jobId) { return this.json(`/api/jobs/${jobId}`); },
  molds() { return this.json('/api/molds'); },
  pails() { return this.json('/api/inventory/pails'); },
  bays() { return this.json('/api/cure/bays'); },
  cureRejections(bayId) {
    const q = bayId ? `?bay_id=${bayId}` : '';
    return this.json('/api/cure/rejections' + q);
  },
  doorLog(bayId) {
    const q = bayId ? `?bay_id=${bayId}` : '';
    return this.json('/api/cure/door-log' + q);
  },
  samples(jobId) {
    const q = jobId ? `?job_id=${jobId}` : '';
    return this.json('/api/qa/samples' + q);
  },
  claimMold(body) {
    return this.json('/api/actions/claim-mold', { method: 'POST', body: JSON.stringify(body) });
  },
  pour(body) {
    return this.json('/api/actions/pour', { method: 'POST', body: JSON.stringify(body) });
  },
  pourWeight(body) {
    return this.json('/api/actions/pour-weight', { method: 'POST', body: JSON.stringify(body) });
  },
  enterCure(body) {
    return this.json('/api/actions/enter-cure', { method: 'POST', body: JSON.stringify(body) });
  },
  // 乙路径：断线期间只登记影子计时条
  shadowStart(body) {
    return this.json('/api/cure/shadow-start', { method: 'POST', body: JSON.stringify(body) });
  },
  // 探头/磁吸恢复后，影子行原子升正（正式行从 0 起）
  promoteShadow(timerId, body = {}) {
    return this.json(`/api/cure/timers/${timerId}/promote`, { method: 'POST', body: JSON.stringify(body) });
  },
  setDoor(bayId, closed, note = '') {
    return this.json(`/api/cure/bays/${bayId}/door`, {
      method: 'POST', body: JSON.stringify({ closed, note }),
    });
  },
  setProbe(bayId, ok, note = '') {
    return this.json(`/api/cure/bays/${bayId}/probe`, {
      method: 'POST', body: JSON.stringify({ ok, note }),
    });
  },
  draftJob(body) {
    return this.json('/api/jobs/draft', { method: 'POST', body: JSON.stringify(body) });
  },
  handbook() { return this.json('/api/handbook'); },
  openCuts() { return this.json('/api/open-cuts'); },
};
