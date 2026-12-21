<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Promotion, Setting, VideoPlay } from '@element-plus/icons-vue'

import AppNav from '@/components/AppNav.vue'
import { fetchAmrCapabilities, optimizeAmrScheduling } from '@/services/amrScheduling'
import '@/assets/styles/agent-workspace.css'

const policies = [
  { value: 'ppo', label: '注意力 PPO（本算法）' },
  { value: 'npr', label: 'NPR' },
  { value: 'mtt', label: 'MTT' },
  { value: 'lit', label: 'LIT' },
  { value: 'mup', label: 'MUP' },
  { value: 'mpp', label: 'MPP' },
  { value: 'earliest_need', label: 'EDD' },
  { value: 'feed_starved', label: 'feed_starved' },
]
const form = ref({ policy: 'ppo', amr_count: 20, seed: 101, demand_factor: 1 })
const capabilities = ref(null)
const loading = ref(false)
const result = ref(null)
const error = ref('')

const metrics = computed(() => result.value?.metrics || {})
const scenario = computed(() => result.value?.scenario || {})
const twinUrl = computed(() => {
  if (typeof window === 'undefined') return ''
  const host = window.location.hostname || '127.0.0.1'
  return `http://${host}:8765/index.html`
})

onMounted(async () => {
  try {
    capabilities.value = await fetchAmrCapabilities()
  } catch (e) {
    // 后端未启动时页面仍可展示，运行时会提示错误。
  }
})

async function run() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  result.value = null
  const started = Date.now()
  try {
    result.value = await optimizeAmrScheduling({
      policy: form.value.policy,
      amr_count: Number(form.value.amr_count),
      seed: Number(form.value.seed),
      demand_factor: Number(form.value.demand_factor),
    })
    ElMessage.success(`调度方案已生成，用时 ${((Date.now() - started) / 1000).toFixed(1)} 秒`)
  } catch (e) {
    error.value = e?.message || '调度运行失败'
    ElMessage.error(error.value)
  } finally {
    loading.value = false
  }
}

function fmt(value, digits = 1) {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed.toFixed(digits) : '—'
}

function percent(value) {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? `${(parsed * 100).toFixed(1)}%` : '—'
}

function openTwin() {
  window.open(twinUrl.value, '_blank')
}
</script>

<template>
  <div class="schedule-page">
    <AppNav />

    <div class="amr-page">
      <section class="amr-hero">
        <div>
          <p class="eyebrow">AMR Fleet Scheduling</p>
          <h2>V32 供料车间 AMR 集群调度</h2>
          <p class="desc">
            48 个工位 · 2×2 设备 + 2 格通道 · 20 台 AMR · 132 个订单（含 15 个随机急单）。
            目标：最小化最大完工时间（makespan）。PPO 的动作空间为 NPR / MTT / LIT / MUP / MPP / EDD / feed_starved 七条派单规则。
          </p>
        </div>
        <el-button v-if="capabilities" text bg @click="openTwin">
          <el-icon style="margin-right:4px"><VideoPlay /></el-icon>打开数字孪生
        </el-button>
      </section>

      <section class="amr-card">
        <div class="amr-card-head">
          <h3><el-icon><Setting /></el-icon>调度参数</h3>
          <el-button type="primary" :loading="loading" @click="run">
            <el-icon style="margin-right:4px"><Promotion /></el-icon>运行调度仿真
          </el-button>
        </div>
        <el-form label-width="100px" class="amr-form">
          <el-form-item label="调度策略">
            <el-select v-model="form.policy" style="width: 260px">
              <el-option v-for="p in policies" :key="p.value" :label="p.label" :value="p.value" />
            </el-select>
          </el-form-item>
          <el-form-item label="AMR 数量">
            <el-input-number v-model="form.amr_count" :min="1" :max="60" />
          </el-form-item>
          <el-form-item label="随机种子">
            <el-input-number v-model="form.seed" :min="0" :max="2147483647" />
          </el-form-item>
          <el-form-item label="需求倍率">
            <el-input-number v-model="form.demand_factor" :min="0.25" :max="10" :step="0.25" />
          </el-form-item>
        </el-form>
        <p class="amr-tip">
          说明：完整精确仿真在 20 台 AMR 下约需数分钟；AMR 数量、策略、需求倍率或种子变化后重新从 t=0 运行。
        </p>
        <el-alert v-if="error" type="error" :title="error" :closable="false" show-icon />
      </section>

      <section v-if="result" class="amr-card">
        <div class="amr-card-head">
          <h3>调度结果</h3>
          <span class="amr-runid">run_id: {{ result.run_id }}</span>
        </div>
        <el-descriptions :column="3" border size="small">
          <el-descriptions-item label="调度策略">
            {{ scenario.policy_label || scenario.policy }}（{{ scenario.policy }}）
          </el-descriptions-item>
          <el-descriptions-item label="AMR 数量">{{ scenario.amr_count }}</el-descriptions-item>
          <el-descriptions-item label="随机种子">{{ scenario.seed }}</el-descriptions-item>
          <el-descriptions-item label="最大完工时间 makespan">
            {{ metrics.completed ? `${fmt(metrics.makespan_s)} s` : '未完成' }}
          </el-descriptions-item>
          <el-descriptions-item label="完成订单">
            {{ metrics.completed_orders }} / {{ metrics.total_orders }}
          </el-descriptions-item>
          <el-descriptions-item label="急单完成">
            {{ metrics.urgent_completed_orders }} / {{ metrics.urgent_orders }}
          </el-descriptions-item>
          <el-descriptions-item label="停线时间">
            {{ fmt(metrics.material_starvation_station_seconds) }} s
          </el-descriptions-item>
          <el-descriptions-item label="交通等待">
            {{ fmt(metrics.traffic_wait_s) }} s
          </el-descriptions-item>
          <el-descriptions-item label="车辆利用率（makespan 期间）">
            {{ percent(metrics.vehicle_utilization_over_makespan) }}
          </el-descriptions-item>
        </el-descriptions>
        <el-table :data="[metrics]" size="small" style="margin-top: 16px">
          <el-table-column prop="makespan_s" label="makespan (s)" />
          <el-table-column prop="finished_units" label="完成零件数" />
          <el-table-column prop="traffic_wait_s" label="交通等待 (s)" />
          <el-table-column prop="charge_queue_wait_s" label="充电排队 (s)" />
          <el-table-column label="结果来源">
            <template #default>仿真（非真实工厂数据）</template>
          </el-table-column>
        </el-table>
        <p class="amr-tip">
          数字孪生：启动 <code>backend/core/tools/amr_supply/project/scripts/live_sim_server_v32.py</code>
          后点击右上角“打开数字孪生”；静态回放可打开
          <code>backend/core/tools/amr_supply/project/outputs/workshop_live_v32/index.html</code>。
        </p>
      </section>
    </div>
  </div>
</template>

<style scoped>
.amr-page { padding: 24px 32px 48px; max-width: 1240px; margin: 0 auto; }
.amr-hero { display: flex; justify-content: space-between; gap: 24px; align-items: flex-end; margin-bottom: 20px; }
.eyebrow { letter-spacing: .18em; font-size: 12px; color: #6b7a90; text-transform: uppercase; margin: 0 0 6px; }
.amr-hero h2 { margin: 0 0 8px; font-size: 24px; color: #1f2d3d; }
.desc { margin: 0; color: #55657a; line-height: 1.7; max-width: 780px; }
.amr-card { background: #fff; border: 1px solid #e4eaf1; border-radius: 12px; padding: 20px 22px; margin-bottom: 18px; box-shadow: 0 8px 22px rgba(24, 47, 78, .05); }
.amr-card-head { display: flex; justify-content: space-between; align-items: center; gap: 16px; margin-bottom: 14px; }
.amr-card-head h3 { margin: 0; display: flex; align-items: center; gap: 8px; font-size: 16px; color: #1f2d3d; }
.amr-form { display: flex; flex-wrap: wrap; gap: 4px 28px; }
.amr-tip { color: #7a8898; font-size: 12px; line-height: 1.7; margin: 6px 0 0; }
.amr-runid { color: #8b98a8; font-size: 12px; }
</style>
