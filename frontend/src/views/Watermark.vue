<template>
  <div>
    <div class="page-head">
      <div>
        <h1>水位读</h1>
        <p>当前缓冲深度相对软硬水位；成功条数与深度并排看，稀样跳过单列，不许拿别的账冒充。</p>
      </div>
      <button class="secondary" @click="load">刷新</button>
    </div>
    <div class="hero-strip" v-if="w">
      <div class="stat"><b>{{ w.depth }}</b><span>当前深度</span></div>
      <div class="stat"><b>{{ w.admitted_total }}</b><span>成功入缓总条数</span></div>
      <div class="stat"><b>{{ w.downsample_skipped }}</b><span>稀样跳过笔数</span></div>
      <div class="stat"><b>{{ w.soft_water }}</b><span>软水位</span></div>
      <div class="stat"><b>{{ w.hard_water }}</b><span>硬水位</span></div>
      <div class="stat"><b>{{ w.buffer_cap }}</b><span>缓冲上限</span></div>
    </div>
    <div class="panel" v-if="w">
      <p>
        软水位：
        <span class="tag" :class="w.over_soft ? 'warn' : 'ok'">{{ w.over_soft ? "已过" : "未过" }}</span>
        硬水位：
        <span class="tag" :class="w.over_hard ? 'bad' : 'ok'">{{ w.over_hard ? "已过" : "未过" }}</span>
      </p>
      <p>
        稀样听法：
        <span class="tag" :class="w.downsample_mode === '时间窗' ? 'warn' : 'ok'">
          {{ w.downsample_mode === "时间窗" ? "时间窗留一" : "序号模取" }}
        </span>
      </p>
      <p class="mono">成功入缓按态分布：{{ JSON.stringify(w.admitted_by_status) }}</p>
      <p class="msg">深度只数在缓/待补；稀样跳过不占缓冲、不计入深度，与硬水位挤旧、急抛、离线待补各是各的账。</p>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from "vue";
import { api } from "../api";
const w = ref(null);
async function load() {
  w.value = await api.get("/水位读");
}
onMounted(load);
</script>
