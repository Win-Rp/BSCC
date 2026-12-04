<template>
  <el-dialog
    v-model="visible"
    class="payment-dialog"
    width="min(440px, calc(100vw - 32px))"
    :title="translateText('确认解锁完整详情')"
    :close-on-click-modal="!creating"
    append-to-body
    align-center
  >
    <div class="payment-checkout">
      <CheckoutPrice
        v-if="pricing"
        :amount-cents="amountCents"
        :original-amount-cents="hasOffer ? pricing.original_amount_cents : null"
        :remaining-seconds="remainingSeconds"
      />

      <section v-if="showQr && order" class="payment-checkout__scan">
        <strong>{{ translateText(channelNames[order.pay_channel]) }} · {{ translateText("扫码支付") }}</strong>
        <img :src="qrCodeDataUrl" :alt="translateText('支付二维码')" width="184" height="184" />
        <p>{{ translateText("支付成功后自动解锁") }}</p>
        <el-button text :loading="checking" @click="checkPaymentStatus(true)">
          {{ translateText("刷新支付状态") }}
        </el-button>
      </section>

      <el-form v-else class="payment-checkout__form" label-position="top" @submit.prevent="handleCreateOrder">
        <p v-if="paymentError" class="payment-checkout__error" role="alert">{{ paymentError }}</p>
        <el-form-item :label="translateText('支付方式')">
          <el-radio-group v-model="selectedChannel" :disabled="loadingChannels || creating">
            <el-radio-button value="alipay" :disabled="!paymentAvailability.alipay">{{ translateText("支付宝") }}</el-radio-button>
            <el-radio-button value="wechat" :disabled="!paymentAvailability.wechat">{{ translateText("微信支付") }}</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item :label="translateText('联系方式')">
          <el-input
            v-model="contact"
            :placeholder="translateText('邮箱 / 手机号 / 微信号')"
            :disabled="creating"
            maxlength="64"
          />
        </el-form-item>
        <el-button
          v-if="channelError"
          class="payment-checkout__action"
          :loading="loadingChannels"
          @click="loadPaymentConfig"
        >
          {{ translateText("重新加载支付方式") }}
        </el-button>
        <el-button
          v-else
          type="danger"
          class="payment-checkout__action"
          native-type="submit"
          :loading="creating"
          :disabled="loadingChannels || !paymentAvailability[selectedChannel] || !pricing"
        >
          {{ translateText(remainingSeconds === 0 ? "按原价生成付款码" : "生成付款码") }}
        </el-button>
      </el-form>

      <details v-if="order" class="payment-checkout__details">
        <summary>{{ translateText("订单详情") }}</summary>
        <dl>
          <dt>{{ translateText("订单号") }}</dt>
          <dd>{{ order.order_no }}</dd>
          <dt>{{ translateText("文件份数") }}</dt>
          <dd>{{ order.b_file_count }}</dd>
        </dl>
      </details>
    </div>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import QRCode from "qrcode";
import CheckoutPrice from "@/components/CheckoutPrice.vue";
import { useAppI18n } from "@/composables/useAppI18n";
import { createOrder, getOrderStatus, getPublicSiteConfig, type OrderInfo, type PromoPricingSummary } from "@/services/api";
import { saveOrderNo } from "@/services/session";

const props = defineProps<{
  modelValue: boolean;
  taskNo: string;
  pricing: PromoPricingSummary | null;
  remainingSeconds: number | null;
}>();
const emit = defineEmits<{
  "update:modelValue": [value: boolean];
  "order-created": [order: OrderInfo];
  "refresh-offer": [];
  paid: [];
}>();

const { locale, translateText } = useAppI18n();
const channelNames = { alipay: "支付宝", wechat: "微信支付" };
const contact = ref("");
const selectedChannel = ref<"alipay" | "wechat">("alipay");
const paymentAvailability = ref({ alipay: false, wechat: false });
const loadingChannels = ref(false);
const channelError = ref(false);
const creating = ref(false);
const checking = ref(false);
const order = ref<OrderInfo | null>(null);
const status = ref("");
const qrCodeDataUrl = ref("");
const createError = ref("");
let pollTimer: number | undefined;

const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit("update:modelValue", value)
});
const hasOffer = computed(() => Boolean(props.pricing?.promo_active && props.remainingSeconds));
const quotedAmountCents = computed(() => {
  return (hasOffer.value ? props.pricing?.effective_amount_cents : props.pricing?.original_amount_cents) ?? 0;
});
const expiredOrder = computed(() => Boolean(order.value?.promo_expires_at && props.remainingSeconds === 0));
const showQr = computed(() => Boolean(order.value && qrCodeDataUrl.value && !expiredOrder.value && status.value !== "closed"));
const amountCents = computed(() => showQr.value && order.value ? order.value.amount_cents : quotedAmountCents.value);
const paymentError = computed(() => {
  if (channelError.value) return translateText("加载支付方式失败");
  if (createError.value) return createError.value;
  if (expiredOrder.value) return translateText("优惠已结束，付款码已失效。");
  if (status.value === "closed") return translateText("本单支付二维码已失效");
  return "";
});

async function loadPaymentConfig() {
  loadingChannels.value = true;
  channelError.value = false;
  try {
    const config = await getPublicSiteConfig(locale.value);
    paymentAvailability.value = { alipay: config.alipay_enabled, wechat: config.wechat_enabled };
    if (!paymentAvailability.value[selectedChannel.value] && config.wechat_enabled) selectedChannel.value = "wechat";
    else if (!paymentAvailability.value[selectedChannel.value] && config.alipay_enabled) selectedChannel.value = "alipay";
    channelError.value = !config.alipay_enabled && !config.wechat_enabled;
  } catch {
    channelError.value = true;
  } finally {
    loadingChannels.value = false;
  }
}

async function handleCreateOrder() {
  if (creating.value || loadingChannels.value || !paymentAvailability.value[selectedChannel.value] || !quotedAmountCents.value) return;
  if (!contact.value.trim()) {
    ElMessage.warning(translateText("请填写联系方式，便于根据订单排查问题"));
    return;
  }

  const requestedTask = props.taskNo;
  creating.value = true;
  createError.value = "";
  try {
    const createdOrder = await createOrder(requestedTask, contact.value.trim(), selectedChannel.value, locale.value, quotedAmountCents.value);
    if (requestedTask !== props.taskNo) return;

    window.clearInterval(pollTimer);
    qrCodeDataUrl.value = "";
    order.value = createdOrder;
    status.value = createdOrder.status;
    emit("order-created", createdOrder);
    saveOrderNo(createdOrder.order_no);
    if (createdOrder.status === "paid") {
      finishPayment();
    } else if (createdOrder.qr_code_url) {
      const image = await QRCode.toDataURL(createdOrder.qr_code_url, { margin: 3, width: 280 });
      if (order.value?.order_no !== createdOrder.order_no) return;
      qrCodeDataUrl.value = image;
      if (visible.value) startPolling();
    } else {
      createError.value = createdOrder.payment_message || translateText("生成支付二维码失败");
    }
  } catch (error) {
    if (requestedTask !== props.taskNo) return;
    createError.value = error instanceof Error ? translateText(error.message) : translateText("创建订单失败");
    emit("refresh-offer");
  } finally {
    creating.value = false;
  }
}

function finishPayment() {
  window.clearInterval(pollTimer);
  ElMessage.success(translateText("支付成功，本次任务已解锁完整详情"));
  visible.value = false;
  emit("paid");
}

function startPolling() {
  window.clearInterval(pollTimer);
  if (status.value !== "pending") return;
  void checkPaymentStatus();
  pollTimer = window.setInterval(() => void checkPaymentStatus(), 2500);
}

async function checkPaymentStatus(manual = false) {
  if (!order.value || checking.value) return;
  const orderNo = order.value.order_no;
  checking.value = true;
  try {
    const state = await getOrderStatus(orderNo);
    if (order.value?.order_no !== orderNo) return;
    status.value = state.status;
    if (state.status === "paid") finishPayment();
    else if (state.status === "closed") window.clearInterval(pollTimer);
  } catch (error) {
    if (manual) ElMessage.error(error instanceof Error ? error.message : translateText("查询支付状态失败"));
  } finally {
    checking.value = false;
  }
}

watch(visible, (open) => {
  if (open) {
    void loadPaymentConfig();
    if (order.value?.qr_code_url) startPolling();
  } else {
    window.clearInterval(pollTimer);
  }
});

watch(() => props.taskNo, () => {
  window.clearInterval(pollTimer);
  order.value = null;
  status.value = "";
  qrCodeDataUrl.value = "";
  createError.value = "";
});

watch(() => props.remainingSeconds, (seconds) => {
  if (seconds === 0) {
    createError.value = "";
    if (visible.value && expiredOrder.value) void checkPaymentStatus();
  }
});

onBeforeUnmount(() => window.clearInterval(pollTimer));
</script>

<style scoped>
.payment-checkout {
  display: grid;
  gap: 16px;
}

.payment-checkout__scan p,
.payment-checkout__details {
  color: #56504d;
  font-size: 13px;
}

.payment-checkout__scan {
  display: grid;
  justify-items: center;
  gap: 8px;
  text-align: center;
}

.payment-checkout__scan img {
  display: block;
  background: #fff;
}

.payment-checkout__scan p,
.payment-checkout__error {
  margin: 0;
}

.payment-checkout__form :deep(.el-form-item) {
  margin-bottom: 14px;
}

.payment-checkout__error {
  margin-bottom: 12px;
  color: #b91c35;
  font-size: 13px;
}

.payment-checkout__action {
  width: 100%;
  min-height: 42px;
  border-radius: 9px;
  font-weight: 650;
}

.payment-checkout__action.el-button--danger {
  --el-button-bg-color: #b91c35;
  --el-button-border-color: #b91c35;
  --el-button-hover-bg-color: #a51930;
  --el-button-hover-border-color: #a51930;
}

.payment-checkout__details {
  border-top: 1px solid #eee3de;
  padding-top: 10px;
}

.payment-checkout__details summary {
  cursor: pointer;
}

.payment-checkout__details dl {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 6px 12px;
  margin-bottom: 0;
}

.payment-checkout__details dd {
  margin: 0;
  overflow-wrap: anywhere;
}
</style>
