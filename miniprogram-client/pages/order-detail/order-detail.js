const app = getApp();
const { hidePrivateShareMenu } = require('../../utils/share');

Page({
  data: {
    orderSn: '',
    order: null,
    slotPickerIndex: 0,
    slotNeedsSelection: false
  },

  onLoad(options) {
    if (options.sn) {
      this.setData({ orderSn: options.sn });
      this.loadOrderDetail(options.sn);
    }
  },

  onShow() {
    hidePrivateShareMenu();
  },

  loadOrderDetail(orderSn) {
    wx.showLoading({ title: '加载中...' });
    app.request({
      url: `/client/orders/${orderSn}`,
      success: (res) => {
        wx.hideLoading();
        if (res.data) {
          const options = res.data.delivery_options || [];
          const selectedIndex = options.findIndex(option => option.key === res.data.delivery_slot_key);
          this.setData({
            order: res.data,
            slotPickerIndex: Math.max(0, selectedIndex),
            slotNeedsSelection: Boolean(res.data.can_change_delivery_slot && selectedIndex < 0)
          });
        }
      },
      fail: () => {
        wx.hideLoading();
      }
    });
  },

  onDeliverySlotChange(e) {
    const order = this.data.order;
    if (!order || !order.can_pay) return;
    const choice = (order.delivery_options || [])[Number(e.detail.value)];
    if (!choice) return;
    this.applyDeliverySlot(choice);
  },

  chooseFirstDeliverySlot() {
    const order = this.data.order;
    const choice = order && (order.delivery_options || [])[0];
    if (choice) this.applyDeliverySlot(choice);
  },

  applyDeliverySlot(choice) {
    const order = this.data.order;
    wx.showLoading({ title: '更新时段中...' });
    app.request({
      url: `/client/orders/${encodeURIComponent(order.order_sn)}/delivery-slot`,
      method: 'PUT',
      data: { delivery_slot_key: choice.key },
      success: () => {
        wx.hideLoading();
        this.loadOrderDetail(order.order_sn);
      },
      fail: () => {
        wx.hideLoading();
        this.loadOrderDetail(order.order_sn);
      }
    });
  },

  async continuePay() {
    const order = this.data.order;
    if (!order || !order.can_pay) {
      wx.showToast({ title: '当前订单不能支付', icon: 'none' });
      return;
    }
    if (this.data.slotNeedsSelection) {
      wx.showToast({ title: '请先重新选择送达时段', icon: 'none' });
      return;
    }

    try {
      await app.payWechatOrder(order.order_sn);
      wx.showToast({
        title: '支付成功',
        icon: 'success'
      });
      setTimeout(() => {
        this.loadOrderDetail(order.order_sn);
      }, 300);
    } catch (error) {
      if (error && error.statusCode === 409 && error.data && error.data.delivery_options) {
        wx.showToast({ title: '时段已变化，请重新选择', icon: 'none' });
        this.loadOrderDetail(order.order_sn);
        return;
      }
      const errorMessage = error && error.errMsg ? String(error.errMsg) : '';
      if (errorMessage.includes('cancel')) {
        wx.showToast({ title: '已取消支付', icon: 'none' });
        return;
      }
      wx.showToast({ title: '支付失败', icon: 'none' });
    }
  },

  cancelOrder() {
    const order = this.data.order;
    if (!order || !order.can_cancel) {
      wx.showToast({ title: '当前订单不能取消', icon: 'none' });
      return;
    }

    wx.showModal({
      title: '取消订单',
      content: '确定要取消这个订单吗？',
      confirmText: '取消订单',
      confirmColor: '#e64340',
      success: (modalRes) => {
        if (!modalRes.confirm) {
          return;
        }

        wx.showLoading({ title: '取消中...' });
        app.request({
          url: `/client/orders/${order.order_sn}/cancel`,
          method: 'POST',
          success: () => {
            wx.hideLoading();
            wx.showToast({ title: '订单已取消', icon: 'success' });
            this.loadOrderDetail(order.order_sn);
          },
          fail: () => {
            wx.hideLoading();
          }
        });
      }
    });
  },

  hideOrder() {
    const order = this.data.order;
    if (!order || !order.can_hide) return;
    wx.showModal({
      title: '删除订单',
      content: '删除后，此订单将不再显示在你的订单列表中；支付和退款记录仍会保留用于对账。确定删除吗？',
      confirmText: '删除',
      confirmColor: '#e64340',
      success: (modalRes) => {
        if (!modalRes.confirm) return;
        wx.showLoading({ title: '删除中...' });
        app.request({
          url: `/client/orders/${encodeURIComponent(order.order_sn)}`,
          method: 'DELETE',
          success: () => {
            wx.hideLoading();
            wx.showToast({ title: '已从我的订单移除', icon: 'none' });
            wx.redirectTo({ url: '/pages/orders/orders' });
          },
          fail: () => wx.hideLoading()
        });
      }
    });
  },

  goToCustomerService() {
    const orderSn = this.data.order && this.data.order.order_sn;
    const suffix = orderSn ? `?sn=${encodeURIComponent(orderSn)}` : '';
    wx.navigateTo({ url: `/pages/customer-service/customer-service${suffix}` });
  },

  goBack() {
    wx.navigateBack();
  }
});
