const { loadApp, loadPage } = require('../helpers/loadPage');
const fs = require('fs');
const path = require('path');

describe('售后联系页', () => {
  test('读取后台设置，客服电话为主要操作，订单号可复制', () => {
    const app = loadApp();
    const page = loadPage('pages/customer-service/customer-service');
    app.request = jest.fn(({ success }) => success({ data: {
      phone: '400-123-4567', service_hours: '每天 08:00–20:00', wechat_enabled: true
    } }));

    page.onLoad({ sn: 'ORD202612250001' });
    expect(app.request).toHaveBeenCalledWith(expect.objectContaining({
      url: '/client/customer-service', auth: false
    }));
    expect(page.data).toEqual(expect.objectContaining({
      phone: '400-123-4567', serviceHours: '每天 08:00–20:00',
      wechatEnabled: true, orderSn: 'ORD202612250001', loading: false
    }));

    page.callPhone();
    expect(wx.makePhoneCall).toHaveBeenCalledWith(expect.objectContaining({ phoneNumber: '400-123-4567' }));
    page.copyOrderSn();
    expect(wx.setClipboardData).toHaveBeenCalledWith({ data: 'ORD202612250001' });

    const wxml = fs.readFileSync(path.resolve(__dirname, '../../pages/customer-service/customer-service.wxml'), 'utf8');
    expect(wxml.indexOf('拨打客服电话')).toBeLessThan(wxml.indexOf('联系微信客服'));
    expect(wxml).toContain('open-type="contact"');
  });

  test('未设置号码时不会尝试拨号，且微信客服默认关闭', () => {
    const app = loadApp();
    const page = loadPage('pages/customer-service/customer-service');
    app.request = jest.fn(({ success }) => success({ data: {
      phone: '', service_hours: '', wechat_enabled: false
    } }));
    page.onLoad({});
    page.callPhone();
    expect(wx.makePhoneCall).not.toHaveBeenCalled();
    expect(page.data.wechatEnabled).toBe(false);
  });
});
