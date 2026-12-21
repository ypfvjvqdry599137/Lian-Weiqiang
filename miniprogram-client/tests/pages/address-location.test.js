const fs = require('fs');
const path = require('path');
const { loadPage } = require('../helpers/loadPage');

test('address picker starts in the approximate area and saves only the confirmed place', () => {
  const wxml = fs.readFileSync(path.resolve(__dirname, '../../pages/address/address.wxml'), 'utf8');
  expect(wxml).toContain('优先显示大致区域');

  const page = loadPage('pages/address/address');
  page.goToAdd();
  page.chooseLocation();
  wx.getPrivacySetting.mock.calls[0][0].success({ needAuthorization: false });
  expect(wx.getFuzzyLocation).toHaveBeenCalledWith(expect.objectContaining({ type: 'gcj02' }));
  expect(wx.chooseLocation).not.toHaveBeenCalled();

  wx.getFuzzyLocation.mock.calls[0][0].success({ longitude: 118.5, latitude: 24.9 });
  expect(wx.hideLoading).toHaveBeenCalled();
  expect(wx.chooseLocation).toHaveBeenCalledTimes(1);
  expect(wx.chooseLocation.mock.calls[0][0]).toEqual(expect.objectContaining({
    longitude: 118.5,
    latitude: 24.9
  }));
  expect(page.data.form.address).toBe('');

  page.chooseLocation();
  wx.getPrivacySetting.mock.calls[1][0].success({ needAuthorization: false });
  expect(wx.getFuzzyLocation).toHaveBeenCalledTimes(1);
  wx.chooseLocation.mock.calls[0][0].success({
    name: '收货点',
    address: '测试路1号',
    longitude: 118.6,
    latitude: 24.8
  });
  expect(page.data['form.address']).toBe('测试路1号收货点');
  expect(page.data['form.detail_address']).toBe('');
  expect(page.data['form.lng']).toBe(118.6);
  expect(page.data['form.lat']).toBe(24.8);
});

test('address picker falls back to ordinary map selection when positioning fails', () => {
  const page = loadPage('pages/address/address');
  page.goToAdd();
  page.chooseLocation();
  wx.getPrivacySetting.mock.calls[0][0].success({ needAuthorization: false });
  wx.getFuzzyLocation.mock.calls[0][0].fail({ errMsg: 'getFuzzyLocation:fail auth deny' });

  expect(wx.chooseLocation).toHaveBeenCalledTimes(1);
  expect(wx.chooseLocation.mock.calls[0][0]).not.toHaveProperty('latitude');
  expect(wx.chooseLocation.mock.calls[0][0]).not.toHaveProperty('longitude');
  wx.chooseLocation.mock.calls[0][0].fail({ errMsg: 'chooseLocation:fail auth deny' });
  expect(wx.showToast).toHaveBeenCalledWith({ title: '地图打开失败，请检查定位权限', icon: 'none' });
  page.chooseLocation();
  wx.getPrivacySetting.mock.calls[1][0].success({ needAuthorization: false });
  expect(wx.getFuzzyLocation).toHaveBeenCalledTimes(2);
});

test('address picker ignores invalid positioning coordinates', () => {
  const page = loadPage('pages/address/address');
  page.goToAdd();
  page.chooseLocation();
  wx.getPrivacySetting.mock.calls[0][0].success({ needAuthorization: false });
  wx.getFuzzyLocation.mock.calls[0][0].success({ longitude: null, latitude: null });

  expect(wx.chooseLocation.mock.calls[0][0]).not.toHaveProperty('latitude');
  expect(wx.chooseLocation.mock.calls[0][0]).not.toHaveProperty('longitude');
});
