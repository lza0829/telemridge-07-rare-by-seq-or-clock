<template>
  <div>
    <div class="page-head">
      <div>
        <h1>稀样骨</h1>
        <p>背压为降采样时的留样参数。留哪一笔由策略页的「稀样留样听法」拨杆决定，这里只调数字。</p>
      </div>
      <button class="secondary" @click="load">刷新</button>
    </div>
    <div class="panel" v-if="pol">
      <div class="row">
        <label
          >稀样间隔 N（序号模取档用）
          <input v-model.number="n" type="number" min="1" />
        </label>
        <label
          >时间窗毫秒（时间窗留一档用）
          <input v-model.number="winMs" type="number" min="1" />
        </label>
        <button @click="save">保存稀样参数</button>
        <button class="secondary" @click="setMode">切到降采样背压</button>
      </div>
      <p class="msg">
        眼下听法：
        <span class="tag" :class="pol.downsample_mode === '模取' ? 'ok' : 'warn'">
          {{ pol.downsample_mode === "模取" ? "按序号留 · seq % N == 1" : "按时间留 · 每窗仅首笔入缓" }}
        </span>
        （拨杆在策略页，间隔数字顶替不了它）
      </p>
      <p class="msg">
        当前 N={{ pol.downsample_n }} · 时间窗={{ pol.downsample_window_ms }}ms · 背压={{ pol.backpressure }}
      </p>
      <p class="msg" :class="{ err }">{{ msg }}</p>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from "vue";
import { api } from "../api";

const pol = ref(null);
const n = ref(3);
const winMs = ref(1000);
const msg = ref("");
const err = ref(false);

async function load() {
  pol.value = await api.get("/稀样骨");
  n.value = pol.value.downsample_n;
  winMs.value = pol.value.downsample_window_ms;
}
async function save() {
  err.value = false;
  try {
    pol.value = await api.post("/策略页", {
      downsample_n: n.value,
      downsample_window_ms: winMs.value,
    });
    msg.value = "已保存稀样间隔与时间窗（听法拨杆未动）";
  } catch (e) {
    err.value = true;
    msg.value = String(e.message || e);
  }
}
async function setMode() {
  pol.value = await api.post("/策略页", {
    backpressure: "降采样",
    downsample_n: n.value,
    downsample_window_ms: winMs.value,
  });
  msg.value = "背压已切降采样";
}
onMounted(load);
</script>
