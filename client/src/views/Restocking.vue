<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div v-if="initializing" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="initError" class="error">{{ initError }}</div>
    <div v-else>
      <!-- Budget selector -->
      <div class="card">
        <div class="budget-header">
          <div>
            <div class="budget-label">{{ t('restocking.budget') }}</div>
            <div class="budget-value">{{ formatCurrency(budget, currentCurrency) }}</div>
          </div>
          <div class="budget-range-labels">
            {{ formatCurrency(0, currentCurrency) }} - {{ formatCurrency(sliderMax, currentCurrency) }}
          </div>
        </div>
        <input
          v-model.number="budget"
          type="range"
          class="budget-slider"
          min="0"
          :max="sliderMax"
          :step="SLIDER_STEP"
          :aria-label="t('restocking.budget')"
        />
        <p class="budget-hint">{{ t('restocking.budgetHint') }}</p>
      </div>

      <!-- Summary stats -->
      <div class="stats-grid">
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.totalCost') }}</div>
          <div class="stat-value">{{ formatCurrency(recommendation.total_cost, currentCurrency) }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">{{ t('restocking.remainingBudget') }}</div>
          <div class="stat-value">{{ formatCurrency(recommendation.remaining_budget, currentCurrency) }}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">{{ t('restocking.itemsSelected') }}</div>
          <div class="stat-value">{{ recommendation.items.length }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('restocking.leadTime') }}</div>
          <div class="stat-value">{{ t('restocking.leadTimeDays', { days: recommendation.lead_time_days }) }}</div>
        </div>
      </div>

      <!-- Order result banners -->
      <div v-if="placedOrder" class="banner banner-success">
        <span>{{ t('restocking.orderPlaced', { orderNumber: placedOrder.order_number, days: placedOrder.lead_time_days }) }}</span>
        <router-link to="/orders" class="banner-link">{{ t('restocking.viewOrders') }}</router-link>
      </div>
      <div v-if="orderError" class="banner banner-error">{{ orderError }}</div>

      <!-- Recommendations -->
      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.recommendations') }} ({{ recommendation.items.length }})</h3>
          <button
            type="button"
            class="btn-primary"
            :disabled="!canPlaceOrder"
            @click="placeOrder"
          >
            {{ submitting ? t('restocking.placingOrder') : t('restocking.placeOrder') }}
          </button>
        </div>

        <div v-if="recError" class="error">{{ recError }}</div>
        <div v-else-if="recommendation.items.length === 0" class="empty-state">
          {{ t('restocking.noItems') }}
        </div>
        <div v-else :class="['table-container', { 'is-refreshing': recLoading }]">
          <table>
            <thead>
              <tr>
                <th>{{ t('restocking.table.sku') }}</th>
                <th>{{ t('restocking.table.itemName') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th class="num">{{ t('restocking.table.quantity') }}</th>
                <th class="num">{{ t('restocking.table.unitCost') }}</th>
                <th class="num">{{ t('restocking.table.lineTotal') }}</th>
                <th class="num">{{ t('restocking.table.leadTime') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in recommendation.items" :key="item.sku">
                <td><strong>{{ item.sku }}</strong></td>
                <td>
                  {{ translateProductName(item.name) }}
                  <span v-if="isPartial(item)" class="badge warning partial-badge">{{ t('restocking.partial') }}</span>
                </td>
                <td>
                  <span :class="['badge', item.trend]">{{ t(`trends.${item.trend}`) }}</span>
                </td>
                <td class="num">{{ item.quantity.toLocaleString() }}</td>
                <td class="num">{{ formatCurrencyWithDecimals(item.unit_cost, currentCurrency, 2) }}</td>
                <td class="num"><strong>{{ formatCurrency(item.line_total, currentCurrency) }}</strong></td>
                <td class="num">{{ t('restocking.leadTimeDays', { days: item.lead_time_days }) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrency, formatCurrencyWithDecimals } from '../utils/currency.js'

// Slider granularity in USD; the max is rounded up to a multiple of SLIDER_MAX_ROUND
const SLIDER_STEP = 50
const SLIDER_MAX_ROUND = 100
const DEBOUNCE_MS = 250

export default {
  name: 'Restocking',
  setup() {
    const { t, currentCurrency, translateProductName } = useI18n()

    // Budget is always kept in USD; formatCurrency only converts for display
    const budget = ref(0)
    const sliderMax = ref(0)

    const initializing = ref(true)
    const initError = ref(null)

    const recommendation = ref({ items: [], total_cost: 0, remaining_budget: 0, lead_time_days: 0 })
    const recLoading = ref(false)
    const recError = ref(null)

    // Full demand gap per SKU, used only to flag partially filled items
    const demandGaps = ref({})

    const submitting = ref(false)
    const placedOrder = ref(null)
    const orderError = ref(null)

    let debounceTimer = null
    // Monotonic request id: only the most recent request may write results,
    // so a slow older response cannot overwrite a newer one.
    let requestSeq = 0

    const canPlaceOrder = computed(() =>
      recommendation.value.items.length > 0 && !submitting.value && !recLoading.value
    )

    const isPartial = (item) => {
      const gap = demandGaps.value[item.sku]
      return gap !== undefined && item.quantity < gap
    }

    const loadRecommendations = async () => {
      const seq = ++requestSeq
      recLoading.value = true
      try {
        const data = await api.getRestockRecommendations(budget.value)
        if (seq !== requestSeq) return
        recommendation.value = data
        recError.value = null
      } catch (err) {
        if (seq !== requestSeq) return
        recError.value = 'Failed to load recommendations: ' + err.message
        console.error('Restock recommendations error:', err)
      } finally {
        if (seq === requestSeq) recLoading.value = false
      }
    }

    const loadDemandGaps = async () => {
      // Optional enhancement: failure here just hides the "Partial" badges
      try {
        const forecasts = await api.getDemandForecasts()
        const gaps = {}
        for (const f of forecasts) {
          gaps[f.item_sku] = Math.max(0, f.forecasted_demand - f.current_demand)
        }
        demandGaps.value = gaps
      } catch (err) {
        console.error('Demand forecast load error:', err)
      }
    }

    const initialize = async () => {
      try {
        initializing.value = true
        initError.value = null
        // A zero-budget call is used only to learn max_useful_budget (cost to fill every gap)
        const [base] = await Promise.all([api.getRestockRecommendations(0), loadDemandGaps()])
        const maxUseful = Number(base.max_useful_budget) || 0
        sliderMax.value = Math.max(SLIDER_MAX_ROUND, Math.ceil(maxUseful / SLIDER_MAX_ROUND) * SLIDER_MAX_ROUND)
        // Default to roughly half the max, snapped to the slider step
        budget.value = Math.round(sliderMax.value / 2 / SLIDER_STEP) * SLIDER_STEP
        await loadRecommendations()
      } catch (err) {
        initError.value = 'Failed to load restocking data: ' + err.message
        console.error('Restocking init error:', err)
      } finally {
        initializing.value = false
      }
    }

    watch(budget, () => {
      if (initializing.value) return
      // Clear the previous outcome so the banner never describes a stale budget
      placedOrder.value = null
      orderError.value = null
      // Mark as loading right away (not only once the debounced request fires) so
      // Place Order can't submit while the table still shows the previous budget.
      recLoading.value = true
      if (debounceTimer) clearTimeout(debounceTimer)
      debounceTimer = setTimeout(() => {
        debounceTimer = null
        loadRecommendations()
      }, DEBOUNCE_MS)
    })

    const placeOrder = async () => {
      if (!canPlaceOrder.value) return
      submitting.value = true
      placedOrder.value = null
      orderError.value = null
      try {
        placedOrder.value = await api.createRestockOrder(budget.value)
      } catch (err) {
        const detail = err.response && err.response.data && err.response.data.detail
        orderError.value = detail
          ? `${t('restocking.orderFailed')}: ${typeof detail === 'string' ? detail : JSON.stringify(detail)}`
          : t('restocking.orderFailed')
        console.error('Place restock order error:', err)
      } finally {
        submitting.value = false
      }
    }

    onMounted(initialize)

    onBeforeUnmount(() => {
      if (debounceTimer) clearTimeout(debounceTimer)
      // Invalidate any in-flight request so it does not write after unmount
      requestSeq++
    })

    return {
      t,
      currentCurrency,
      translateProductName,
      formatCurrency,
      formatCurrencyWithDecimals,
      SLIDER_STEP,
      budget,
      sliderMax,
      initializing,
      initError,
      recommendation,
      recLoading,
      recError,
      submitting,
      placedOrder,
      orderError,
      canPlaceOrder,
      isPartial,
      placeOrder
    }
  }
}
</script>

<style scoped>
.budget-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  margin-bottom: 1rem;
  gap: 1rem;
}

.budget-label {
  font-size: 0.875rem;
  font-weight: 500;
  color: #64748b;
  text-transform: uppercase;
  letter-spacing: 0.025em;
}

.budget-value {
  font-size: 2.25rem;
  font-weight: 700;
  color: #0f172a;
  line-height: 1.2;
}

.budget-range-labels {
  font-size: 0.813rem;
  color: #64748b;
}

.budget-slider {
  width: 100%;
  accent-color: #0f172a;
  cursor: pointer;
}

.budget-hint {
  margin-top: 0.75rem;
  font-size: 0.875rem;
  color: #64748b;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
}

.btn-primary {
  background: #0f172a;
  color: #ffffff;
  border: none;
  border-radius: 8px;
  padding: 0.625rem 1.25rem;
  font-size: 0.875rem;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s;
}

.btn-primary:hover:not(:disabled) {
  background: #1e293b;
}

.btn-primary:disabled {
  background: #cbd5e1;
  color: #64748b;
  cursor: not-allowed;
}

.banner {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  padding: 0.875rem 1.25rem;
  border-radius: 8px;
  margin-bottom: 1.5rem;
  font-size: 0.875rem;
  font-weight: 500;
}

.banner-success {
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  color: #166534;
}

.banner-error {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #991b1b;
}

.banner-link {
  color: #166534;
  font-weight: 600;
  white-space: nowrap;
}

.empty-state {
  padding: 2rem;
  text-align: center;
  color: #64748b;
}

.num {
  text-align: right;
}

.partial-badge {
  margin-left: 0.5rem;
}

.is-refreshing {
  opacity: 0.6;
  transition: opacity 0.15s;
}
</style>
