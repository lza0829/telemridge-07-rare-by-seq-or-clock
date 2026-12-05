<template>
  <div>
    <div class="page-head">
      <div>
        <h1>入缓条</h1>
        <p>上行采样写入缓冲；降采样背压下按策略页听法裁决，每笔序号可抄。</p>
      </div>
      <button class="secondary" @click="load">刷新</button>
    </div>
    <div class="panel">
      <div class="row">
        <label
          >端编号
          <input v-model.number="deviceId" type="number" min="1" />
        </label>
        <label
          >载荷
          <input v-model="payload" placeholder="如 温22.1" />
        </label>
        <button @click="send">写入一笔</button>
        <label
          >连写笔数
          <input v-model.number="burstN" type="number" min="1" max="200" />
        </label>
        <button class="secondary" @click="sendBurst">连续快写</button>
      </div>
      <p class="msg">
        当前听法：
        <span class="tag" :class="mode === '时间窗' ? 'warn' : 'ok'">
          {{ mode === "时间窗" ? "时间窗留一（窗内仅首笔）" : "序号模取（seq % N == 1）" }}
        </span>
      </p>
      <p class="msg" :class="{ err }">{{ msg }}</p>
      <p class="msg" v-if="lastBurst.length">
        上一串连写：成功序号 {{ lastBurst.accepted.join(", ") || "（无）" }} ｜
        跳过序号 {{ lastBurst.skipped.join(", ") || "（无）" }} ｜ 成功 {{ lastBurst.accepted.length }}
        笔，深度差 {{ depthDelta }} 格
      </p>
    </div>
    <div class="panel">
      <table>
        <thead>
          <tr>
            <th>序</th>
            <th>端</th>
            <th>载荷</th>
            <th>态</th>
            <th>时间（秒）</th>
            <th>墙钟毫秒</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.id">
            <td>{{ r.seq }}</td>
            <td>{{ r.device_name }}</td>
            <td>{{ r.payload }}</td>
            <td><span class="tag" :class="r.status === '在缓' ? 'ok' : r.status === '稀样' ? 'warn' : 'bad'">{{ r.status }}</span></td>
            <td class="mono">{{ r.at }}</td>
            <td class="mono">{{ r.ts_ms }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from "vue";
import { api } from "../api";

const rows = ref([]);
const deviceId = ref(1);
const payload = ref("温22.0");
const burstN = ref(12);
const msg = ref("");
const err = ref(false);
const mode = ref("模取");
const lastBurst = ref([]);
const depthDelta = ref(0);

async function load() {
  rows.value = await api.get("/入缓条");
  const w = await api.get("/水位读");
  mode.value = w.downsample_mode;
}
async function send() {
  err.value = false;
  try {
    const r = await api.post("/入缓条", { device_id: deviceId.value, payload: payload.value });
    msg.value = JSON.stringify(r);
    await load();
  } catch (e) {
    err.value = true;
    msg.value = String(e.message || e);
  }
}
async function sendBurst() {
  err.value = false;
  const before = (await api.get("/水位读")).depth;
  const results = [];
  try {
    for (let i = 0; i < burstN.value; i += 1) {
      // 逐笔真实连写，序号与时间由后端按当前听法裁决
      results.push(
        await api.post("/入缓条", {
          device_id: deviceId.value,
          payload: `${payload.value}-${i + 1}`,
        })
      );
    }
    lastBurst.value = {
      accepted: results.filter((r) => r.ok).map((r) => r.seq),
      skipped: results.filter((r) => !r.ok).map((r) => r.seq),
    };
    await load();
    const after = (await api.get("/水位读")).depth;
    depthDelta.value = after - before;
    msg.value = `连写 ${results.length} 笔完成`;
  } catch (e) {
    err.value = true;
    msg.value = String(e.message || e);
  }
}
onMounted(load);
</script>
