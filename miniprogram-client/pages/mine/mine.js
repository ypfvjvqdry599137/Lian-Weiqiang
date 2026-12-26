const app = getApp();
const { hidePrivateShareMenu } = require('../../utils/share');

const ORDER_SHORTCUTS = [
  { tab: 'unpaid', label: '待付款', glyph: '付' },
  { tab: 'preparing', label: '待配货', glyph: '备' },
  { tab: 'delivering', label: '配送中', glyph: '送' },
  { tab: 'completed', label: '已完成', glyph: '完' },
  { tab: 'all', label: '全部订单', glyph: '单' }
];

Page({
  data: {
    displayName: '鲜配居用户',
    avatarUrl: '',
    orderShortcuts: ORDER_SHORTCUTS
  },

  onShow() {
    hidePrivateShareMenu();
    const user = app.globalData.userInfo || {};
    this.setData({
      displayName: user.nickname && user.nickname !== '微信用户' ? user.nickname : '鲜配居用户',
      avatarUrl: user.avatar || ''
    });
  },

  goToOrders(e) {
    const tab = e && e.currentTarget && e.currentTarget.dataset.tab;
    const validTab = ORDER_SHORTCUTS.some(item => item.tab === tab) ? tab : 'all';
    wx.redirectTo({ url: `/pages/orders/orders?tab=${validTab}` });
  },

  goToAddresses() {
    wx.navigateTo({ url: '/pages/address/address' });
  },

  goToDeliveryRules() {
    wx.navigateTo({ url: '/pages/delivery-rules/delivery-rules' });
  },

  goToCustomerService() {
    wx.navigateTo({ url: '/pages/customer-service/customer-service' });
  },

  goToPrivacy() {
    wx.navigateTo({ url: '/pages/privacy/privacy' });
  },

  goToIndex() {
    wx.redirectTo({ url: '/pages/index/index' });
  },

  goToCategory() {
    wx.redirectTo({ url: '/pages/category/category' });
  },

  goToCart() {
    wx.redirectTo({ url: '/pages/cart/cart' });
  }
});
