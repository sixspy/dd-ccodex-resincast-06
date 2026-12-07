/* 固化房位页（resincast-06）
 * 契约：探头断线/房门磁吸开 → 正式起表被拒，黄灯只算故障；
 * 温度空白必须显式显示；正式计时栏与影子计时条分列；
 * 拒条（cure_start_rejections）在本页长期展示，拒绝原因不只走弹窗。
 */
const CURE_LAMP_TEXT = {
  fault_yellow: '黄灯·故障',
  run_green: '绿灯·固化运行',
  idle_off: '熄灯·空闲',
};

const CureDesk = {
  props: {
    items: { type: Array, default: () => [] },
    rejections: { type: Array, default: () => [] },
    doorLog: { type: Array, default: () => [] },
    notice: { type: Object, default: () => ({ text: '', err: false }) },
    active: { type: Boolean, default: false },
  },
  emits: ['start-cure', 'shadow-start', 'promote', 'set-door', 'set-probe', 'refresh', 'clear-notice'],
  data() {
    return {
      form: { job_id: 1, bay_id: 3, reason: '探头断线期间登记影子计时' },
      tick: 0,
      offsets: {},
      timer: null,
      pollCount: 0,
    };
  },
  computed: {
    rejectedBays() {
      return this.items.filter((b) => b.last_rejection);
    },
  },
  mounted() {
    this.timer = setInterval(() => {
      this.tick += 1;
      this.pollCount += 1;
      // 每 5 秒回源一次，保持拒条/计时/灯态新鲜；仅在固化页可见时轮询
      if (this.active && this.pollCount % 5 === 0) this.$emit('refresh');
    }, 1000);
  },
  beforeUnmount() {
    if (this.timer) clearInterval(this.timer);
  },
  methods: {
    fmt(sec) {
      const s = Math.max(0, parseInt(sec || 0, 10) || 0);
      const h = Math.floor(s / 3600);
      const m = Math.floor((s % 3600) / 60);
      const r = s % 60;
      const mm = String(m).padStart(2, '0');
      const ss = String(r).padStart(2, '0');
      return h > 0 ? `${String(h).padStart(2, '0')}:${mm}:${ss}` : `${mm}:${ss}`;
    },
    lampText(b) {
      return b.lamp_text || CURE_LAMP_TEXT[b.lamp_code] || '未知';
    },
    displaySeconds(b, kind) {
      const serverSec = kind === 'formal' ? Number(b.formal_elapsed_seconds || 0)
        : Number(b.shadow_elapsed_seconds || 0);
      const t = kind === 'formal' ? b.formal_timer : b.shadow_timer;
      if (!t || t.state !== 'running') return serverSec;
      const key = `${kind}-${t.id}`;
      if (!this.offsets[key]) this.offsets[key] = { base: serverSec, tickAt: this.tick };
      const off = this.offsets[key];
      return off.base + (this.tick - off.tickAt);
    },
    startFormalFor(b) {
      this.$emit('start-cure', { job_id: Number(this.form.job_id), bay_id: b.id });
    },
    startFormalForm() {
      this.$emit('start-cure', { job_id: Number(this.form.job_id), bay_id: Number(this.form.bay_id) });
    },
    startShadowForm() {
      this.$emit('shadow-start', {
        job_id: Number(this.form.job_id), bay_id: Number(this.form.bay_id), reason: this.form.reason,
      });
    },
    startShadowFor(b) {
      this.$emit('shadow-start', {
        job_id: Number(this.form.job_id), bay_id: b.id, reason: '固化页对断线房登记影子计时',
      });
    },
    promote(b) {
      if (b.shadow_timer) this.$emit('promote', { timer_id: b.shadow_timer.id });
    },
    toggleDoor(b) {
      this.$emit('set-door', { bay_id: b.id, closed: b.door_closed ? false : true });
    },
    toggleProbe(b) {
      this.$emit('set-probe', { bay_id: b.id, ok: b.probe_ok ? false : true });
    },
    bayName(id) {
      const b = this.items.find((x) => x.id === id);
      return b ? b.bay_code : `#${id}`;
    },
  },
  template: `
    <div class="rc-cure">
      <div class="rc-card rc-cure-gate">
        <h2>固化房位 · 探头闸</h2>
        <p class="rc-gate-rule">
          主链路 <b>温控探头断禁开固化计时</b>：探头无温度读数，或房门磁吸未闭合，
          任何人按正式起表都会被拒绝并落「拒条」。<b>黄灯亮而温度空白时，黄灯只算故障，不算固化；
          秒表走了也不算固化。</b>
        </p>
        <div v-if="notice && notice.text" :class="['rc-cure-notice', notice.err ? 'err' : 'ok']">
          <span>{{ notice.text }}</span>
          <button class="rc-notice-close" @click="$emit('clear-notice')">×</button>
        </div>
        <div class="rc-cure-form">
          <label>工单ID
            <input type="number" v-model.number="form.job_id" min="1" />
          </label>
          <label>房位
            <select v-model.number="form.bay_id">
              <option v-for="b in items" :key="b.id" :value="b.id">{{ b.bay_code }}（{{ b.zone }}·目标 {{ b.target_c }}℃）</option>
            </select>
          </label>
          <button class="rc-btn-primary" @click="startFormalForm">正式起表（甲·同事务闸）</button>
          <button class="rc-btn-ghost" @click="startShadowForm">断线影子计时（乙）</button>
          <button class="rc-btn-ghost" @click="$emit('refresh')">刷新</button>
        </div>
        <p class="rc-hint">甲路径：门禁与正式计时同一事务，断线整段退回、正式栏零改。
          乙路径：断线期间只留影子计时条，探头与磁吸恢复后在下方「影子升正」，正式秒从 0 起。</p>
      </div>

      <div class="rc-card">
        <h2>房位实时状态</h2>
        <div class="rc-table-wrap">
          <table class="rc-table rc-cure-table">
            <thead><tr>
              <th>房位</th><th>区域</th><th>温控探头 / 读数</th><th>房门磁吸</th>
              <th>指示灯</th><th>加热排</th><th>正式计时</th><th>影子计时</th><th>状态</th><th>操作</th>
            </tr></thead>
            <tbody>
              <tr v-for="b in items" :key="b.id" :class="['rc-bay-row', b.lamp_code]">
                <td><b>{{ b.bay_code }}</b></td>
                <td>{{ b.zone }}</td>
                <td>
                  <span :class="['rc-sensor', b.probe_ok ? 'ok' : 'bad']">{{ b.probe_ok ? '正常' : '断线' }}</span>
                  <div class="rc-temp">目标 {{ b.target_c }}℃ / 实时
                    <b v-if="b.live_c == null" class="rc-temp-blank">— 空白</b>
                    <b v-else>{{ b.live_c }}℃</b>
                  </div>
                </td>
                <td>
                  <span :class="['rc-sensor', b.door_closed ? 'ok' : 'bad']">{{ b.door_closed ? '闭合' : '开启' }}</span>
                </td>
                <td>
                  <span :class="['rc-lamp', 'rc-lamp-' + (b.lamp_code || 'idle_off')]"><i></i>{{ lampText(b) }}</span>
                </td>
                <td><span :class="['rc-sensor', b.heating_on ? 'ok' : 'idle']">{{ b.heating_on ? '通电' : '断电' }}</span></td>
                <td class="rc-timer-cell">
                  <span :class="{ 'rc-timer-zero': !b.formal_timer }">{{ b.formal_timer ? fmt(displaySeconds(b, 'formal')) : '00:00' }}</span>
                  <div class="rc-sub">{{ b.formal_timer ? ('计时行 #' + b.formal_timer.id) : '正式栏停零' }}</div>
                </td>
                <td class="rc-timer-cell">
                  <span v-if="b.shadow_timer" class="rc-shadow-time">{{ fmt(displaySeconds(b, 'shadow')) }}</span>
                  <span v-else class="rc-muted">—</span>
                  <div class="rc-sub" v-if="b.shadow_timer">影子行 #{{ b.shadow_timer.id }}（不计固化）</div>
                </td>
                <td>{{ b.status }}</td>
                <td class="rc-ops">
                  <button class="rc-btn-mini" @click="startFormalFor(b)">正式起表</button>
                  <button v-if="b.lamp_code === 'fault_yellow' && !b.shadow_timer"
                          class="rc-btn-mini rc-btn-shadow" @click="startShadowFor(b)">影子计时</button>
                  <button v-if="b.shadow_timer" class="rc-btn-mini rc-btn-promote" @click="promote(b)">影子升正</button>
                  <button class="rc-btn-mini" @click="toggleDoor(b)">{{ b.door_closed ? '模拟开门' : '关门复位' }}</button>
                  <button class="rc-btn-mini" @click="toggleProbe(b)">{{ b.probe_ok ? '标记探头断线' : '探头复位' }}</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-for="b in rejectedBays" :key="'rej-' + b.id" class="rc-row-reject">
          <span class="rc-rej-tag">拒条 · {{ b.bay_code }}</span>
          <span>{{ b.last_rejection.recorded_at }} · {{ b.last_rejection.operator }} · {{ b.last_rejection.reason }}</span>
        </div>
      </div>

      <div class="rc-cure-cols">
        <div class="rc-card">
          <h2>起表拒条记录（固化页可见）</h2>
          <p v-if="!rejections.length" class="rc-muted">暂无拒条。</p>
          <ul class="rc-reject-list">
            <li v-for="r in rejections" :key="r.id">
              <span class="rc-rej-tag">{{ bayName(r.bay_id) }}</span>
              <span class="rc-rej-reason">{{ r.reason }}</span>
              <span class="rc-rej-meta">{{ r.recorded_at }} · {{ r.operator }} · {{ r.path === 'shadow' ? '影子车道' : '正式车道' }}</span>
            </li>
          </ul>
        </div>
        <div class="rc-card">
          <h2>房门磁吸日志</h2>
          <p v-if="!doorLog.length" class="rc-muted">暂无磁吸日志。</p>
          <ul class="rc-door-log">
            <li v-for="d in doorLog" :key="d.id">
              <span :class="['rc-sensor', d.state === 'closed' ? 'ok' : 'bad']">{{ d.state === 'closed' ? '闭合' : '开启' }}</span>
              <span class="rc-rej-meta">{{ bayName(d.bay_id) }} · {{ d.recorded_at }} · {{ d.operator }}</span>
              <span class="rc-door-detail">{{ d.note }}</span>
            </li>
          </ul>
        </div>
      </div>
    </div>
  `,
};
