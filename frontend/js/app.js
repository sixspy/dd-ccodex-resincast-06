const { createApp } = Vue;

createApp({
  components: {
    LoginGate, MetricDashboard, JobsDesk, CureDesk, InventoryDesk, QaDesk, HandbookPanel,
  },
  data() {
    return {
      user: null,
      tab: 'dash',
      tiles: {},
      busyBays: 0,
      lowPails: 0,
      shadowActive: 0,
      faultBays: [],
      jobs: [],
      bays: [],
      pails: [],
      samples: [],
      handbook: [],
      molds: [],
      cureRejections: [],
      cureDoorLog: [],
      cureNotice: { text: '', err: false },
      flash: '',
      flashErr: false,
      modal: null,
      pourForm: { job_id: 1, vacuum_kpa: 90, clamp_ok: true },
      claimForm: { job_id: 1, mold_id: 1, lane: 'A' },
    };
  },
  async mounted() {
    if (RcApi.token) {
      try {
        const me = await RcApi.json('/api/me');
        this.user = me.user;
        await this.refresh();
      } catch (_) {
        RcApi.setToken('');
      }
    }
  },
  methods: {
    onLogin(u) { this.user = u; this.refresh(); },
    logout() { RcApi.setToken(''); this.user = null; },
    async refresh() {
      this.flash = '';
      const m = await RcApi.metrics();
      this.tiles = m.tiles;
      this.busyBays = m.busy_bays;
      this.lowPails = m.low_pails;
      this.shadowActive = m.shadow_active || 0;
      this.faultBays = m.fault_bays || [];
      const j = await RcApi.jobs();
      this.jobs = j.items;
      const b = await RcApi.bays();
      this.bays = b.items;
      const p = await RcApi.pails();
      this.pails = p.items;
      const s = await RcApi.samples();
      this.samples = s.items;
      const h = await RcApi.handbook();
      this.handbook = h.sections;
      const molds = await RcApi.molds();
      this.molds = molds.items;
      try {
        const rj = await RcApi.cureRejections();
        this.cureRejections = rj.items;
        const dl = await RcApi.doorLog();
        this.cureDoorLog = dl.items;
      } catch (_) {
        // 拒条/磁吸日志为增强读取面，旧服务或缺表时不阻塞主界面
      }
    },
    openPour() { this.modal = 'pour'; },
    openClaim() { this.modal = 'claim'; },
    closeModal() { this.modal = null; },
    async submitPour() {
      try {
        await RcApi.pour(this.pourForm);
        this.flash = '浇注动作已提交';
        this.flashErr = false;
        this.closeModal();
        await this.refresh();
      } catch (e) {
        this.flash = e.message;
        this.flashErr = true;
      }
    },
    async submitClaim() {
      try {
        await RcApi.claimMold(this.claimForm);
        this.flash = '占模成功';
        this.flashErr = false;
        this.closeModal();
        await this.refresh();
      } catch (e) {
        this.flash = e.message;
        this.flashErr = true;
      }
    },
    clearCureNotice() {
      this.cureNotice = { text: '', err: false };
    },
    async _cureAction(promiseFactory, okText) {
      try {
        const r = await promiseFactory();
        this.cureNotice = { text: okText(r), err: false };
        await this.refresh();
      } catch (e) {
        // 拒绝原因必须留在固化页（拒条已由后端落库，refresh 会拉到新记录）
        this.cureNotice = { text: `操作被拒绝：${e.message}（拒条已记入固化页）`, err: true };
        try { await this.refresh(); } catch (_) { /* 刷新失败保留就地原因 */ }
      }
    },
    submitCure(payload) {
      return this._cureAction(
        () => RcApi.enterCure(payload),
        (r) => `正式起表成功：工单 ${r.job.job_code} 已进入「固化中」，正式计时行从零开始`,
      );
    },
    submitShadow(payload) {
      return this._cureAction(
        () => RcApi.shadowStart(payload),
        (r) => `影子计时 #${r.timer.id} 已登记：仅作断线期间影子条，不计入固化中，正式栏停 0 秒`,
      );
    },
    submitPromote({ timer_id }) {
      return this._cureAction(
        () => RcApi.promoteShadow(timer_id),
        (r) => `影子 #${r.shadow.id} 已原子升正为正式计时 #${r.timer.id}，断线影子 ${r.shadow.elapsed_seconds} 秒未抬入，正式从 0 起`,
      );
    },
    setDoorState({ bay_id, closed }) {
      return this._cureAction(
        () => RcApi.setDoor(bay_id, closed, closed ? '现场关门复位' : '现场开门演练'),
        () => (closed ? '房门磁吸已记为闭合，探头闸可放行（仍需探头有读数）' : '房门磁吸已记为开启，正式起表将被拒绝'),
      );
    },
    setProbeState({ bay_id, ok }) {
      return this._cureAction(
        () => RcApi.setProbe(bay_id, ok, ok ? '按复位口诀重插探头，读数回显' : '标记探头断线'),
        () => (ok ? '探头状态已恢复为正常；请以温度读数回显为准，再执行起表/升正' : '探头已标记断线：黄灯故障，禁止正式起表'),
      );
    },
  },
  template: `
    <div class="rc-shell">
      <login-gate v-if="!user" @ok="onLogin" />
      <template v-else>
        <header class="rc-topbar">
          <div class="rc-brand">树脂冷铸 · {{ user.display_name }}</div>
          <nav class="rc-nav">
            <button :class="{active: tab==='dash'}" @click="tab='dash'">指标台</button>
            <button :class="{active: tab==='jobs'}" @click="tab='jobs'">工单</button>
            <button :class="{active: tab==='cure'}" @click="tab='cure'">固化</button>
            <button :class="{active: tab==='inv'}" @click="tab='inv'">料桶</button>
            <button :class="{active: tab==='qa'}" @click="tab='qa'">硬度</button>
            <button :class="{active: tab==='book'}" @click="tab='book'">须知</button>
            <button class="rc-btn-ghost" @click="logout">退出</button>
          </nav>
        </header>
        <div v-if="flash" :class="['rc-flash', flashErr ? 'err' : 'ok']">{{ flash }}</div>
        <metric-dashboard v-show="tab==='dash'" :tiles="tiles" :busy-bays="busyBays" :low-pails="lowPails"
          :fault-bays="faultBays" :shadow-active="shadowActive"
          @open-pour="openPour" @open-claim="openClaim" />
        <jobs-desk v-show="tab==='jobs'" :items="jobs" />
        <cure-desk v-show="tab==='cure'" :items="bays" :rejections="cureRejections"
          :door-log="cureDoorLog" :notice="cureNotice" :active="tab==='cure'"
          @start-cure="submitCure" @shadow-start="submitShadow" @promote="submitPromote"
          @set-door="setDoorState" @set-probe="setProbeState" @refresh="refresh"
          @clear-notice="clearCureNotice" />
        <inventory-desk v-show="tab==='inv'" :items="pails" />
        <qa-desk v-show="tab==='qa'" :items="samples" />
        <handbook-panel v-show="tab==='book'" :sections="handbook" />
        <div v-if="modal==='pour'" class="rc-modal-backdrop" @click.self="closeModal">
          <div class="rc-modal">
            <h2>开浇注</h2>
            <div class="rc-field"><label>工单ID</label><input type="number" v-model.number="pourForm.job_id" /></div>
            <div class="rc-field"><label>真空 kPa</label><input type="number" v-model.number="pourForm.vacuum_kpa" /></div>
            <div class="rc-field"><label>合模到位</label><input type="checkbox" v-model="pourForm.clamp_ok" /></div>
            <button class="rc-btn-primary" @click="submitPour">确认浇注</button>
            <button class="rc-btn-ghost" @click="closeModal">取消</button>
          </div>
        </div>
        <div v-if="modal==='claim'" class="rc-modal-backdrop" @click.self="closeModal">
          <div class="rc-modal">
            <h2>占模具</h2>
            <div class="rc-field"><label>工单ID</label><input type="number" v-model.number="claimForm.job_id" /></div>
            <div class="rc-field"><label>模具ID</label><input type="number" v-model.number="claimForm.mold_id" /></div>
            <div class="rc-field"><label>车道</label><input v-model="claimForm.lane" /></div>
            <button class="rc-btn-primary" @click="submitClaim">确认占用</button>
            <button class="rc-btn-ghost" @click="closeModal">取消</button>
          </div>
        </div>
      </template>
    </div>
  `,
}).mount('#app');
