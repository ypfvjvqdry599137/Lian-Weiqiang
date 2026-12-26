const { loadPage } = require('../helpers/loadPage');
const fs = require('fs');
const path = require('path');

describe('我的页面', () => {
  let page;

  beforeEach(() => {
    page = loadPage('pages/mine/mine');
  });

  test('订单快捷入口进入对应筛选', () => {
    page.goToOrders({ currentTarget: { dataset: { tab: 'preparing' } } });
    expect(wx.redirectTo).toHaveBeenCalledWith({ url: '/pages/orders/orders?tab=preparing' });
    page.goToOrders({ currentTarget: { dataset: { tab: 'invalid' } } });
    expect(wx.redirectTo).toHaveBeenLastCalledWith({ url: '/pages/orders/orders?tab=all' });
  });

  test('地址与配送规则使用现有页面', () => {
    page.goToAddresses();
    page.goToDeliveryRules();
    expect(wx.navigateTo).toHaveBeenNthCalledWith(1, { url: '/pages/address/address' });
    expect(wx.navigateTo).toHaveBeenNthCalledWith(2, { url: '/pages/delivery-rules/delivery-rules' });
  });

  test('隐私入口打开说明页，未保留旧版客服和桌面快捷入口', () => {
    const wxml = fs.readFileSync(path.resolve(__dirname, '../../pages/mine/mine.wxml'), 'utf8');
    expect(wxml).not.toContain('联系客服');
    expect(wxml).not.toContain('快捷打开小程序');
    page.goToPrivacy();
    expect(wx.navigateTo).toHaveBeenCalledWith({ url: '/pages/privacy/privacy' });
  });

  test('售后联系入口打开客服电话与微信客服页面', () => {
    page.goToCustomerService();
    expect(wx.navigateTo).toHaveBeenCalledWith({ url: '/pages/customer-service/customer-service' });
  });
});
