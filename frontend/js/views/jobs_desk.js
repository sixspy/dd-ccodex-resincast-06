const JobsDesk = {
  props: ['items'],
  data() {
    return {
      expandedId: null,
      timelines: {},
      loadingId: null,
      errors: {},
    };
  },
  methods: {
    async toggleTimeline(j) {
      if (this.expandedId === j.id) {
        this.expandedId = null;
        return;
      }
      this.expandedId = j.id;
      if (this.timelines[j.id]) return;
      this.loadingId = j.id;
      try {
        const detail = await RcApi.jobDetail(j.id);
        this.timelines[j.id] = detail.timeline || [];
      } catch (e) {
        this.errors[j.id] = e.message;
      } finally {
        this.loadingId = null;
      }
    },
    phaseClass(phase) {
      if (phase === '固化') return 'rc-tl-cure';
      if (phase === '影子计时') return 'rc-tl-shadow';
      return 'rc-tl-normal';
    },
  },
  template: `
    <div class="rc-card"><h2>浇注工单</h2>
      <p class="rc-hint">工单状态必须与固化房探头/磁吸日志对得上：探头断线期间不得出现「固化中」，
        时间线不得多出一条与断开日志矛盾的「固化开始」。</p>
      <div class="rc-table-wrap">
      <table class="rc-table"><thead><tr>
        <th>工单号</th><th>模具</th><th>配方</th><th>固化房位</th><th>状态</th><th>时间线</th>
      </tr></thead>
      <tbody>
        <template v-for="j in items" :key="j.id">
          <tr :class="{ 'rc-job-curing': j.status === '固化中' }">
            <td>{{ j.job_code }}</td>
            <td>{{ j.mold_code }}</td>
            <td>{{ j.recipe_code }}</td>
            <td>{{ j.bay_code || '—' }}</td>
            <td><span :class="['rc-job-status', 'st-' + j.status]">{{ j.status }}</span></td>
            <td><button class="rc-btn-mini" @click="toggleTimeline(j)">
              {{ expandedId === j.id ? '收起' : '查看时间线' }}</button></td>
          </tr>
          <tr v-if="expandedId === j.id" class="rc-timeline-row">
            <td colspan="6">
              <div v-if="loadingId === j.id" class="rc-muted">时间线加载中…</div>
              <div v-else-if="errors[j.id]" class="rc-cure-notice err">{{ errors[j.id] }}</div>
              <ul v-else class="rc-timeline">
                <li v-for="t in (timelines[j.id] || [])" :key="t.id">
                  <span :class="['rc-tl-phase', phaseClass(t.phase)]">{{ t.phase }}</span>
                  <span class="rc-tl-msg">{{ t.message }}</span>
                  <span class="rc-rej-meta">{{ t.at }}</span>
                </li>
                <li v-if="!(timelines[j.id] || []).length" class="rc-muted">暂无时间线记录</li>
              </ul>
            </td>
          </tr>
        </template>
      </tbody></table>
      </div>
    </div>
  `,
};
