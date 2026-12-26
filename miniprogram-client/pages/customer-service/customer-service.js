const app = getApp();
const { hidePrivateShareMenu } = require('../../utils/share');

Page({
  data: {
    phone: '',
    serviceHours: '',
    wechatEnabled: false,
    orderSn: '',
    loading: true,
    loadFailed: false
  },

  onLoad(options = {}) {
    this.setData({ orderSn: typeof options.sn === 'string' ? options.sn.slice(0, 64) : '' });
    this.loadSettings();
  },

  onShow() {
    hidePrivateShareMenu();
  },

  loadSettings() {
    this.setData({ loading: true, loadFailed: false });
    app.request({
      url: '/client/customer-service',
      auth: false,
      silent: true,
      success: (res) => {
        const settings = res.data || {};
        this.setData({
          phone: settings.phone || '',
          serviceHours: settings.service_hours || '',
          wechatEnabled: settings.wechat_enabled === true,
          loading: false
        });
      },
      fail: () => this.setData({ loading: false, loadFailed: true })
    });
  },

  callPhone() {
    if (!this.data.phone) return;
    wx.makePhoneCall({
      phoneNumber: this.data.phone,
      fail: (error) => {
        if (error && /cancel/i.test(error.errMsg || '')) return;
        wx.showToast({ title: '拨号失败，请稍后重试', icon: 'none' });
      }
    });
  },

  copyOrderSn() {
    if (!this.data.orderSn) return;
    wx.setClipboardData({ data: this.data.orderSn });
  }
});
