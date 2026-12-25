const app = getApp();
const { hidePrivateShareMenu } = require('../../utils/share');
const DEFAULT_INTRO = '配送范围和运费按收货地址所属区域计算，实际费用以提交订单页为准。';

function formatKilometers(meters) {
  return (Number(meters) / 1000).toFixed(1).replace(/\.0$/, '');
}

function formatZone(zone) {
  const nearby = Number(zone.nearby_free_radius) || 0;
  const minimum = Number(zone.minimum_order_amount) || 0;
  const fee = Number(zone.delivery_fee) || 0;
  const threshold = zone.free_delivery_threshold == null ? null : Number(zone.free_delivery_threshold);
  const deliveryTime = String(zone.delivery_time || '').trim();
  return {
    id: zone.id,
    name: zone.zone_name,
    radiusText: `配送范围：距区域中心 ${formatKilometers(zone.radius)} 公里内`,
    nearbyText: nearby > 0 ? `${formatKilometers(nearby)} 公里内免费配送` : '',
    minimumText: minimum > 0 ? `商品满 ¥${zone.minimum_order_amount} 起送` : '无起送金额限制',
    feeText: fee === 0 ? '本区域免配送费' : (nearby > 0
      ? `超出近距离免费范围时，配送费 ¥${zone.delivery_fee}`
      : `配送费 ¥${zone.delivery_fee}`),
    thresholdText: threshold !== null ? `商品满 ¥${zone.free_delivery_threshold} 免配送费` : '',
    deliveryTime: /^\d+$/.test(deliveryTime) ? `${deliveryTime} 分钟` : deliveryTime
  };
}

Page({
  data: {
    zones: [],
    intro: DEFAULT_INTRO,
    loading: true,
    loadFailed: false
  },

  onLoad() {
    this.loadRules();
  },

  onShow() {
    hidePrivateShareMenu();
  },

  loadRules() {
    this.setData({ loading: true, loadFailed: false });
    app.request({
      url: '/client/delivery-zones',
      success: (res) => {
        const zones = res.data && Array.isArray(res.data.zones) ? res.data.zones : [];
        const intro = res.data && typeof res.data.rules_intro === 'string' ? res.data.rules_intro : DEFAULT_INTRO;
        this.setData({ zones: zones.map(formatZone), intro, loading: false });
      },
      fail: () => this.setData({ loading: false, loadFailed: true })
    });
  }
});
