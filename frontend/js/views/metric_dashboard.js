const MetricDashboard = {
  props: ['tiles', 'busyBays', 'lowPails', 'faultBays', 'shadowActive'],
  emits: ['open-pour', 'open-claim'],
  template: `
    <section>
      <div class="rc-tiles">
        <div class="rc-tile" v-for="(n, label) in tiles" :key="label">
          <h3>{{ label }}</h3>
          <div class="num">{{ n }}</div>
        </div>
      </div>
      <div class="rc-actions">
        <button class="rc-btn-primary" @click="$emit('open-pour')">开浇注</button>
        <button class="rc-btn-ghost" @click="$emit('open-claim')">占模具</button>
      </div>

      <div v-if="faultBays && faultBays.length" class="rc-card rc-fault-strip">
        <h2>⚠ 探头/磁吸故障房位（黄灯=故障，不计入固化中）</h2>
        <table class="rc-table"><thead><tr>
          <th>房位</th><th>区域</th><th>目标温度</th><th>实时温度</th><th>探头</th><th>磁吸</th><th>阻断原因</th>
        </tr></thead>
        <tbody>
          <tr v-for="f in faultBays" :key="f.bay_id" class="rc-fault-row">
            <td><b>{{ f.bay_code }}</b></td>
            <td>{{ f.zone }}</td>
            <td>{{ f.target_c }}℃</td>
            <td><b v-if="f.live_c == null" class="rc-temp-blank">空白（无读数）</b><b v-else>{{ f.live_c }}℃</b></td>
            <td>{{ f.probe_ok ? '正常' : '断线' }}</td>
            <td>{{ f.door_closed ? '闭合' : '开启' }}</td>
            <td class="rc-fault-reasons">{{ (f.reasons || []).join('；') }}</td>
          </tr>
        </tbody></table>
        <p class="rc-hint">这些房位的秒表即使在走、黄灯即使亮着，也只是故障态；
          指标台「固化中」块不得因它们加一，加热排不得通电。</p>
      </div>

      <div class="rc-card">
        <p>固化房占用：{{ busyBays }} 间 · 低余量料桶：{{ lowPails }} 桶
          · <span class="rc-shadow-note">影子计时（独立车道，不计入固化中）：{{ shadowActive || 0 }} 条</span>
        </p>
      </div>
    </section>
  `,
};
