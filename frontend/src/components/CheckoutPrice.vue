<template>
  <div class="checkout-price">
    <div class="checkout-price__amounts">
      <span v-if="originalAmountCents !== null" class="checkout-price__original">
        {{ translateText("原价") }} <del>{{ formatMoney(originalAmountCents) }}</del>
      </span>
      <span class="checkout-price__current">
        {{ translateText(originalAmountCents !== null ? "优惠价" : remainingSeconds === 0 ? "原价" : "实付金额") }}
        <strong :class="{ 'checkout-price__discount': originalAmountCents !== null }">
          {{ formatMoney(amountCents) }}
        </strong>
      </span>
    </div>
    <span v-if="remainingSeconds !== null && remainingSeconds > 0" class="checkout-price__countdown" role="timer">
      {{ translateText("优惠倒计时：") }}<strong>{{ remainingSeconds }}{{ secondUnit }}</strong>
    </span>
    <span v-else-if="remainingSeconds === 0" class="checkout-price__countdown">
      {{ translateText("优惠已结束") }}
    </span>
  </div>
</template>

<script setup lang="ts">
import { computed } from "vue";
import { useAppI18n } from "@/composables/useAppI18n";
import { formatMoney } from "@/utils/promo";

defineProps<{
  amountCents: number;
  originalAmountCents: number | null;
  remainingSeconds: number | null;
}>();

const { locale, translateText } = useAppI18n();
const secondUnit = computed(() => {
  const unit = translateText("秒");
  return locale.value.startsWith("zh") || locale.value === "ja" ? unit : ` ${unit}`;
});
</script>

<style scoped>
.checkout-price {
  display: grid;
  gap: 8px;
  padding: 12px;
  border: 1px solid #f2d8dd;
  border-radius: 10px;
  background: #fff5f6;
}

.checkout-price__amounts {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 5px 12px;
  font-variant-numeric: tabular-nums;
}

.checkout-price__original,
.checkout-price__current {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  color: #56504d;
  font-size: 13px;
  white-space: nowrap;
}

.checkout-price__original del {
  font-size: 15px;
  font-weight: 600;
}

.checkout-price__current strong {
  color: #22201e;
  font-size: clamp(26px, 6vw, 34px);
  line-height: 1.05;
  font-weight: 750;
}

.checkout-price__current .checkout-price__discount,
.checkout-price__countdown strong {
  color: #b91c35;
}

.checkout-price__countdown {
  color: #56504d;
  font-size: 13px;
  white-space: nowrap;
}

.checkout-price__countdown strong {
  font-size: 15px;
  font-variant-numeric: tabular-nums;
}
</style>
