const fs = require('fs');
const path = require('path');
const { loadPage } = require('../helpers/loadPage');

test('privacy page describes actual address and order use and opens platform guide', () => {
  const wxml = fs.readFileSync(path.resolve(__dirname, '../../pages/privacy/privacy.wxml'), 'utf8');
  expect(wxml).toContain('模糊位置');
  expect(wxml).toContain('供应商备货单详情');
  expect(wxml).toContain('bindtap="openPrivacyContract"');
  const page = loadPage('pages/privacy/privacy');
  page.onLoad();
  wx.getPrivacySetting.mock.calls[0][0].success({ privacyContractName: '鲜配居用户隐私保护指引' });
  expect(page.data.privacyContractName).toBe('鲜配居用户隐私保护指引');
  page.openPrivacyContract();
  expect(wx.openPrivacyContract).toHaveBeenCalledTimes(1);
});
