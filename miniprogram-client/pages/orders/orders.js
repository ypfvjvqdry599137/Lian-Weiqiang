const app = getApp();
const { hidePrivateShareMenu } = require('../../utils/share');

const TAB_STATUS_MAP = {
  all: null,
  pending: [10, 20, 30, 40],
  unpaid: [10],
  preparing: [20],
  delivering: [30],
  completed: [40, 50],
  canceled: [60, 70]
};

Page({
  data: {
    allOrders: [],
    orders: [],
    currentTab: 'all',
    selectedTabId: 'tab-all'
  },

  onLoad(options = {}) {
    const tab = options.tab;
    const currentTab = Object.prototype.hasOwnProperty.call(TAB_STATUS_MAP, tab) ? tab : 'all';
    this.setData({ currentTab, selectedTabId: `tab-${currentTab}` });
  },

  onShow() {
    hidePrivateShareMenu();
    this.loadOrders();
  },

  switchTab(e) {
    const currentTab = e.currentTarget.dataset.tab;
    this.setData({ currentTab, selectedTabId: `tab-${currentTab}` });
    this.filterOrders();
  },

  loadOrders() {
    wx.showLoading({ title: '加载中...' });
    app.request({
      url: '/client/orders',
      success: (res) => {
        wx.hideLoading();
        const orders = res.data && res.data.orders ? res.data.orders : [];
        this.setData({ allOrders: orders });
        this.filterOrders();
      },
      fail: () => {
        wx.hideLoading();
      }
    });
  },

  filterOrders() {
    const statusList = TAB_STATUS_MAP[this.data.currentTab];
    const orders = statusList
      ? this.data.allOrders.filter(order => statusList.indexOf(order.order_status) !== -1)
      : this.data.allOrders;

    this.setData({ orders });
  },

  goToDetail(e) {
    const orderSn = e.currentTarget.dataset.id;
    wx.navigateTo({
      url: `/pages/order-detail/order-detail?sn=${orderSn}`
    });
  },

  async continuePay(e) {
    const orderSn = e.currentTarget.dataset.sn;
    if (!orderSn) {
      return;
    }

    try {
      await app.payWechatOrder(orderSn);
      wx.showToast({
        title: '支付成功',
        icon: 'success'
      });
      setTimeout(() => {
        this.loadOrders();
      }, 300);
    } catch (error) {
      if (error && error.statusCode === 409 && error.data && error.data.delivery_options) {
        wx.showToast({ title: '请重新选择送达时段', icon: 'none' });
        wx.navigateTo({ url: `/pages/order-detail/order-detail?sn=${encodeURIComponent(orderSn)}` });
        return;
      }
      const errorMessage = error && error.errMsg ? String(error.errMsg) : '';
      if (errorMessage.includes('cancel')) {
        wx.showToast({
          title: '已取消支付',
          icon: 'none'
        });
        return;
      }
      wx.showToast({ title: '支付失败', icon: 'none' });
    }
  },

  cancelOrder(e) {
    const orderSn = e.currentTarget.dataset.sn;
    if (!orderSn) {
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
          url: `/client/orders/${orderSn}/cancel`,
          method: 'POST',
          success: () => {
            wx.hideLoading();
            wx.showToast({ title: '订单已取消', icon: 'success' });
            this.loadOrders();
          },
          fail: () => {
            wx.hideLoading();
          }
        });
      }
    });
  },

  hideOrder(e) {
    const orderSn = e.currentTarget.dataset.sn;
    if (!orderSn) return;
    wx.showModal({
      title: '删除订单',
      content: '删除后，此订单将不再显示在你的订单列表中；支付和退款记录仍会保留用于对账。确定删除吗？',
      confirmText: '删除',
      confirmColor: '#e64340',
      success: (modalRes) => {
        if (!modalRes.confirm) return;
        wx.showLoading({ title: '删除中...' });
        app.request({
          url: `/client/orders/${encodeURIComponent(orderSn)}`,
          method: 'DELETE',
          success: () => {
            wx.hideLoading();
            wx.showToast({ title: '已从我的订单移除', icon: 'none' });
            this.loadOrders();
          },
          fail: () => wx.hideLoading()
        });
      }
    });
  },

  goToIndex() {
    wx.redirectTo({
      url: '/pages/index/index'
    });
  },

  goToCategory() {
    wx.redirectTo({
      url: '/pages/category/category'
    });
  },

  goToCart() {
    wx.redirectTo({
      url: '/pages/cart/cart'
    });
  },

  goToMine() {
    wx.redirectTo({ url: '/pages/mine/mine' });
  }
});
