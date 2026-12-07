const InventoryDesk = {
  props: ['items'],
  template: `
    <div class="rc-card"><h2>树脂料桶</h2>
      <p class="rc-hint">余量只在「浇注记重量」时按实际浇注重量扣减；
        固化起表（含被拒的假起表、断线影子计时）不消耗树脂，料桶余量不得因此下降。</p>
      <table class="rc-table"><thead><tr><th>桶号</th><th>配方</th><th>批次</th><th>余量</th><th>状态</th></tr></thead>
      <tbody>
        <tr v-for="p in items" :key="p.id">
          <td>{{ p.pail_code }}</td>
          <td>{{ p.recipe_code }}</td>
          <td>{{ p.batch_lot }}</td>
          <td><b>{{ p.remain_kg }} kg</b></td>
          <td>{{ p.status }}</td>
        </tr>
      </tbody></table>
    </div>
  `,
};
