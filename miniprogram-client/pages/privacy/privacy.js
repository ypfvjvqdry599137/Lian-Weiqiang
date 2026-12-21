const { hidePrivateShareMenu } = require('../../utils/share');

Page({
  data: {
    privacyContractName: '小程序用户隐私保护指引'
  },

  onLoad() {
    if (typeof wx.getPrivacySetting !== 'function') return;
    wx.getPrivacySetting({
      success: (result) => {
        if (result.privacyContractName) {
          this.setData({ privacyContractName: result.privacyContractName });
        }
      }
    });
  },

  onShow() {
    hidePrivateShareMenu();
  },

  openPrivacyContract() {
    if (typeof wx.openPrivacyContract !== 'function') {
      wx.showToast({ title: '请升级微信后查看完整指引', icon: 'none' });
      return;
    }
    wx.openPrivacyContract({
      fail: () => wx.showToast({ title: '隐私指引暂无法打开', icon: 'none' })
    });
  }
});
