const { formatMoney } = require("../../utils/format");

function buildOfferModel(summary, promo) {
  if (!summary || !summary.payment_required) {
    return null;
  }

  const bFileCount = Math.max(Number(summary.b_file_count || 1), 1);
  const pricing = promo || {};
  const originalUnit = Number(pricing.original_unit_price_cents || 0);
  const effectiveUnit = Number(pricing.effective_unit_price_cents || pricing.promo_unit_price_cents || 0);
  const originalAmount = originalUnit * bFileCount;
  const effectiveAmount = effectiveUnit * bFileCount;
  const savings = Math.max(originalAmount - effectiveAmount, 0);
  const promoActive = Boolean(pricing.promo_active) && savings > 0;
  const orderCountdownSeconds = Math.max(120, Number(pricing.promo_order_countdown_seconds || 300));

  return {
    title: "解锁查重",
    desc: "本次任务已超出免费对比文件额度，解锁后可查看全部重复片段、格式相似项、元数据对比与关键字命中。",
    badge: promoActive ? (pricing.promo_badge || "限时特惠") : "",
    priceText: effectiveUnit > 0 ? formatMoney(effectiveAmount) : "以下单页为准",
    strikeText: promoActive ? formatMoney(originalAmount) : "",
    savingsText: promoActive ? formatMoney(savings) : "",
    unitPriceText: effectiveUnit > 0 ? `${formatMoney(effectiveUnit)} / 份` : "",
    note: promoActive ? (pricing.promo_note || "") : "",
    lossAversion: promoActive ? (pricing.promo_loss_aversion_text || "") : "",
    orderCountdownSeconds,
    bFileCount
  };
}

Component({
  properties: {
    summary: {
      type: Object,
      value: null
    },
    orderNo: {
      type: String,
      value: ""
    },
    promo: {
      type: Object,
      value: null
    }
  },

  data: {
    viewModel: null
  },

  observers: {
    "summary, promo"() {
      this.updateViewModel();
    }
  },

  lifetimes: {
    attached() {
      this.updateViewModel();
    }
  },

  methods: {
    updateViewModel() {
      const viewModel = buildOfferModel(this.data.summary, this.data.promo);
      this.setData({ viewModel });
    },

    handleUnlock() {
      this.triggerEvent("unlock");
    }
  }
});
