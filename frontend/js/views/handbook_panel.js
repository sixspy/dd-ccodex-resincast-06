const HandbookPanel = {
  props: ['sections'],
  template: `
    <div>
      <div class="rc-card rc-mantra-card" v-for="s in sections" :key="s.id"
           :class="{ 'rc-mantra-f06': s.id === 'probe-reset-mantra-f06' }">
        <h3>
          {{ s.title }}
          <span v-if="s.id === 'probe-reset-mantra-f06'" class="rc-mantra-badge">探头复位口诀 · 不能替代读数</span>
        </h3>
        <p>{{ s.body }}</p>
      </div>
    </div>
  `,
};
