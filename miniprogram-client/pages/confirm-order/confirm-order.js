const app = getApp();
const { hidePrivateShareMenu } = require('../../utils/share');
const { isMorningDelivery } = require('../../utils/delivery-schedule');

Page({
  data: {
    products: [],
    totalPrice: '0.00',
    selectedAddress: null,
    deliveryZones: [],
    deliveryZone: null,
    deliverySchedule: null,
    deliveryOptions: [],
    selectedDeliverySlotIndex: 0,
    selectedDeliverySlotKey: '',
    selectedDeliverySlotLabel: '',
    isMorningDelivery: false,
    inRange: false,
    remark: '',
    finalPrice: '0.00',
    effectiveDeliveryFee: '0.00',
    isNearbyFree: false,
    minimumMet: true,
    remainingMinimum: '0.00',
    remainingFreeDelivery: '0.00'
  },

  onLoad() {
    this.loadCart();
    this.loadDeliveryZones();
    // 检查全局地址
    if (app.globalData.selectedAddress) {
      this.setData({ selectedAddress: app.globalData.selectedAddress });
      this.checkDeliveryRange();
    }
  },

  onShow() {
    hidePrivateShareMenu();
    // 更新地址
    if (app.globalData.selectedAddress) {
      this.setData({ selectedAddress: app.globalData.selectedAddress });
      this.checkDeliveryRange();
    }
  },

  loadCart() {
    wx.showLoading({ title: '加载中' });
    app.request({
      url: '/client/cart',
      success: (res) => {
        wx.hideLoading();
        if (res.data) {
          this.setData({
            products: res.data.cart_items || [],
            totalPrice: res.data.total_price || '0.00'
          });
          this.calculateFinalPrice();
          if (this.data.selectedAddress) this.checkDeliveryRange();
        }
      },
      fail: () => {
        wx.hideLoading();
      }
    });
  },

  loadDeliveryZones() {
    app.request({
      url: '/client/delivery-zones',
      success: (res) => {
        if (res.data && res.data.zones) {
          this.setData({ deliveryZones: res.data.zones });
          // 如果已经有地址，检查配送范围
          if (this.data.selectedAddress) {
            this.checkDeliveryRange();
          }
        }
      }
    });
  },

  // 检查配送范围，找到最近的配送区
  checkDeliveryRange() {
    const checkId = (this._deliveryRequestId || 0) + 1;
    this._deliveryRequestId = checkId;
    const addr = this.data.selectedAddress;
    if (!addr) {
      this.setData({ deliveryZone: null, deliverySchedule: null, deliveryOptions: [], selectedDeliverySlotKey: '', isMorningDelivery: false, inRange: false });
      this.calculateFinalPrice();
      return;
    }

    const lng = parseFloat(addr.lng);
    const lat = parseFloat(addr.lat);
    if (!Number.isFinite(lng) || !Number.isFinite(lat)) {
      this.setData({ deliveryZone: null, deliverySchedule: null, deliveryOptions: [], selectedDeliverySlotKey: '', isMorningDelivery: false, inRange: false });
      this.calculateFinalPrice();
      wx.showToast({ title: '请选择带定位的收货地址', icon: 'none' });
      return;
    }

    const goodsTotal = this.data.totalPrice;
    app.request({
      url: '/client/delivery/check',
      method: 'POST',
      data: { lng, lat, goods_total: goodsTotal },
      success: (res) => {
        if (checkId !== this._deliveryRequestId) return;
        const data = res.data || {};
        if (data.available) {
          const schedule = data.delivery_schedule || null;
          const options = schedule && schedule.slot_selection_enabled ? schedule.options || [] : [];
          const previousKey = this.data.selectedDeliverySlotKey;
          const selectedIndex = Math.max(0, options.findIndex(option => option.key === previousKey));
          const selected = options[selectedIndex] || null;
          this.setData({
            deliveryZone: {
              id: data.zone_id,
              zone_name: data.zone_name,
              radius: data.radius,
              delivery_fee: data.base_delivery_fee || data.delivery_fee,
              nearby_free_radius: data.nearby_free_radius,
              effective_delivery_fee: data.effective_delivery_fee,
              quote_goods_total: goodsTotal,
              minimum_order_amount: data.minimum_order_amount,
              free_delivery_threshold: data.free_delivery_threshold,
              delivery_time: data.delivery_time,
              distance: data.distance
            },
            deliverySchedule: schedule,
            deliveryOptions: options,
            selectedDeliverySlotIndex: selectedIndex,
            selectedDeliverySlotKey: selected ? selected.key : '',
            selectedDeliverySlotLabel: selected ? selected.label : '',
            isMorningDelivery: selected ? Boolean(selected.requires_cutoff_notice) : isMorningDelivery(schedule),
            inRange: true
          });
        } else {
          this.setData({ deliveryZone: null, deliverySchedule: null, deliveryOptions: [], selectedDeliverySlotKey: '', isMorningDelivery: false, inRange: false });
        }
        this.calculateFinalPrice();
      },
      fail: () => {
        if (checkId !== this._deliveryRequestId) return;
        this.setData({ deliveryZone: null, deliverySchedule: null, deliveryOptions: [], selectedDeliverySlotKey: '', isMorningDelivery: false, inRange: false });
        this.calculateFinalPrice();
      }
    });
  },
  // 计算两点之间距离（米）
  getDistance(lat1, lng1, lat2, lng2) {
    const radLat1 = lat1 * Math.PI / 180.0;
    const radLat2 = lat2 * Math.PI / 180.0;
    const a = radLat1 - radLat2;
    const b = lng1 * Math.PI / 180.0 - lng2 * Math.PI / 180.0;

    let s = 2 * Math.asin(Math.sqrt(Math.pow(Math.sin(a / 2), 2) +
      Math.cos(radLat1) * Math.cos(radLat2) * Math.pow(Math.sin(b / 2), 2)));
    s = s * 6378137.0;
    s = Math.round(s * 10000) / 10000;
    return s;
  },

  // 计算最终价格
  calculateFinalPrice() {
    const cents = value => Math.round((parseFloat(value) || 0) * 100);
    const goods = cents(this.data.totalPrice);
    const zone = this.data.deliveryZone;
    const minimum = zone ? cents(zone.minimum_order_amount) : 0;
    const freeAt = zone && zone.free_delivery_threshold ? cents(zone.free_delivery_threshold) : null;
    const nearbyFree = zone && Number(zone.nearby_free_radius) > 0 &&
      Number.isFinite(Number(zone.distance)) && Number(zone.distance) <= Number(zone.nearby_free_radius);
    const calculatedFee = zone && !nearbyFree && (freeAt === null || goods < freeAt) ? cents(zone.delivery_fee) : 0;
    const fee = zone && zone.quote_goods_total === this.data.totalPrice && zone.effective_delivery_fee != null
      ? cents(zone.effective_delivery_fee) : calculatedFee;
    this.setData({
      finalPrice: ((goods + fee) / 100).toFixed(2),
      effectiveDeliveryFee: (fee / 100).toFixed(2),
      isNearbyFree: !!nearbyFree,
      isThresholdFree: !!zone && !nearbyFree && freeAt !== null && goods >= freeAt && fee === 0,
      minimumMet: goods >= minimum,
      remainingMinimum: (Math.max(0, minimum - goods) / 100).toFixed(2),
      remainingFreeDelivery: (Math.max(0, (freeAt || 0) - goods) / 100).toFixed(2)
    });
  },

  goToSelectAddress() {
    const selectedId = this.data.selectedAddress ? this.data.selectedAddress.id : '';
    wx.navigateTo({
      url: `/pages/address/address?canSelect=true&selectedId=${selectedId}`
    });
  },

  onRemarkInput(e) {
    this.setData({ remark: e.detail.value });
  },

  onDeliverySlotChange(e) {
    const index = Number(e.detail.value);
    const selected = this.data.deliveryOptions[index];
    if (!selected) return;
    this.setData({
      selectedDeliverySlotIndex: index,
      selectedDeliverySlotKey: selected.key,
      selectedDeliverySlotLabel: selected.label,
      isMorningDelivery: Boolean(selected.requires_cutoff_notice)
    });
  },

  submitOrder() {
    if (this._submitting) return;
    if (!this.data.selectedAddress) {
      wx.showToast({ title: '请先选择收货地址', icon: 'none' });
      return;
    }
    if (!this.data.inRange) {
      wx.showToast({ title: '当前地址不在配送范围内', icon: 'none' });
      return;
    }
    if (!this.data.deliveryZone) {
      wx.showToast({ title: '请先选择配送区域', icon: 'none' });
      return;
    }
    if (!this.data.minimumMet) {
      wx.showToast({ title: `还差¥${this.data.remainingMinimum}起送`, icon: 'none' });
      return;
    }
    if (this.data.deliverySchedule && this.data.deliverySchedule.slot_selection_enabled && !this.data.selectedDeliverySlotKey) {
      wx.showToast({ title: '当前没有可选配送时段，请稍后再试', icon: 'none' });
      return;
    }

    this._submitting = true;
    wx.showLoading({ title: '提交中...' });

    app.request({
      url: '/client/orders',
      method: 'POST',
      data: {
        zone_id: this.data.deliveryZone.id,
        address_id: this.data.selectedAddress.id,
        receiver_name: this.data.selectedAddress.receiver_name,
        receiver_phone: this.data.selectedAddress.receiver_phone,
        receiver_address: this.data.selectedAddress.address,
        expected_total_amount: this.data.finalPrice,
        delivery_slot_key: this.data.selectedDeliverySlotKey || undefined,
        remark: this.data.remark
      },
      success: (res) => {
        wx.hideLoading();
        if (res.data && res.data.order_sn) {
          const orderSn = res.data.order_sn;
          this.payOrder(orderSn);
        } else {
          this._submitting = false;
          wx.showToast({ title: '订单提交失败，请重试', icon: 'none' });
        }
      },
      fail: (error) => {
        this._submitting = false;
        wx.hideLoading();
        if (error && error.statusCode === 409) {
          this.loadCart();
          this.checkDeliveryRange();
        }
      }
    });
  },

  async payOrder(orderSn) {
    try {
      await app.payWechatOrder(orderSn);

      wx.showToast({
        title: '支付成功',
        icon: 'success',
        duration: 2000
      });
      setTimeout(() => {
        wx.redirectTo({
          url: '/pages/orders/orders'
        });
      }, 2000);
    } catch (error) {
      if (error && error.statusCode === 409 && error.data && error.data.delivery_options) {
        wx.showToast({ title: '请重新选择送达时段', icon: 'none' });
        wx.redirectTo({ url: `/pages/order-detail/order-detail?sn=${encodeURIComponent(orderSn)}` });
        return;
      }
      const errorMessage = error && error.errMsg ? String(error.errMsg) : '';
      if (errorMessage.includes('cancel')) {
        wx.showToast({
          title: '已取消支付，可在订单中继续支付',
          icon: 'none'
        });
      } else {
        wx.showToast({ title: '支付失败，请到订单中重试', icon: 'none' });
      }
      setTimeout(() => {
        wx.redirectTo({ url: '/pages/orders/orders' });
      }, 1200);
    }
  }
})
