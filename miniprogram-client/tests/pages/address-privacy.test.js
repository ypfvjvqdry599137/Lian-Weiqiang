const fs = require('fs');
const path = require('path');
const { loadPage } = require('../helpers/loadPage');

test('add button sits at the bottom and opens the form immediately', () => {
  const wxml = fs.readFileSync(path.resolve(__dirname, '../../pages/address/address.wxml'), 'utf8');
  const wxss = fs.readFileSync(path.resolve(__dirname, '../../pages/address/address.wxss'), 'utf8');
  expect(wxml).not.toContain('onPrivacyConsentChange');
  expect(wxml).not.toContain('checkbox');
  expect(wxml).not.toContain('privacyAccepted');
  expect(wxml.indexOf('class="add-btn"')).toBeGreaterThan(wxml.indexOf('class="address-items"'));
  expect(wxss).toContain('bottom: calc(24rpx + env(safe-area-inset-bottom))');

  const page = loadPage('pages/address/address');
  page.goToAdd();
  expect(page.data.mode).toBe('add');
  expect(wx.requirePrivacyAuthorize).not.toHaveBeenCalled();
  expect(wx.getPrivacySetting).not.toHaveBeenCalled();
});

test('previously authorized user can choose a location without another prompt', () => {
  const page = loadPage('pages/address/address');
  page.goToAdd();
  page.onInput({ currentTarget: { dataset: { field: 'receiver_name' } }, detail: { value: '测试' } });
  expect(page.data['form.receiver_name']).toBe('测试');
  page.chooseLocation();
  expect(wx.getFuzzyLocation).not.toHaveBeenCalled();
  wx.getPrivacySetting.mock.calls[0][0].success({ needAuthorization: false });
  expect(wx.requirePrivacyAuthorize).not.toHaveBeenCalled();
  expect(wx.getFuzzyLocation).toHaveBeenCalledTimes(1);
});

test('denying a new privacy permission prevents location collection', () => {
  const page = loadPage('pages/address/address');
  page.goToAdd();
  page.chooseLocation();
  wx.getPrivacySetting.mock.calls[0][0].success({ needAuthorization: true });
  wx.requirePrivacyAuthorize.mock.calls[0][0].fail();
  expect(page.data.mode).toBe('add');
  expect(wx.getFuzzyLocation).not.toHaveBeenCalled();
});

test('leaving the address form ignores late location callbacks', () => {
  const page = loadPage('pages/address/address');
  page.goToAdd();
  page.chooseLocation();
  wx.getPrivacySetting.mock.calls[0][0].success({ needAuthorization: false });
  page.goBack();
  wx.getFuzzyLocation.mock.calls[0][0].success({ longitude: 118.5, latitude: 24.9 });
  expect(wx.chooseLocation).not.toHaveBeenCalled();
});

test('authorized user can save an address', () => {
  const page = loadPage('pages/address/address');
  const requestSpy = jest.spyOn(getApp(), 'request');
  page.goToAdd();
  page.setData({
    form: {
      ...page.data.form,
      receiver_name: '测试用户',
      receiver_phone: '13900000000',
      address: '测试收货地址',
      detail_address: '3号楼2单元601室',
      lng: 118.5,
      lat: 24.9
    }
  });
  page.saveAddress();
  expect(requestSpy).not.toHaveBeenCalled();
  wx.getPrivacySetting.mock.calls[0][0].success({ needAuthorization: false });
  expect(requestSpy).toHaveBeenCalledWith(expect.objectContaining({
    url: '/client/addresses',
    method: 'POST',
    data: expect.objectContaining({
      full_address: '测试收货地址 3号楼2单元601室',
      detail_address: '3号楼2单元601室',
      lng: 118.5,
      lat: 24.9
    })
  }));
  requestSpy.mockRestore();
});

test('address cannot be saved without a building or door number', () => {
  const page = loadPage('pages/address/address');
  const requestSpy = jest.spyOn(getApp(), 'request');
  page.goToAdd();
  page.setData({
    form: {
      ...page.data.form,
      receiver_name: '测试用户',
      receiver_phone: '13900000000',
      address: '测试收货地址',
      lng: 118.5,
      lat: 24.9
    }
  });
  page.saveAddress();
  expect(wx.showToast).toHaveBeenCalledWith({ title: '请填写楼栋门牌号', icon: 'none' });
  expect(requestSpy).not.toHaveBeenCalled();
  requestSpy.mockRestore();
});

test('editing an address restores its separate map and door details', () => {
  const page = loadPage('pages/address/address');
  page.goToEdit({ currentTarget: { dataset: { address: {
    id: 5,
    receiver_name: '测试用户',
    receiver_phone: '13900000000',
    full_address: '测试收货地址 3号楼2单元601室',
    detail_address: '3号楼2单元601室',
    lng: 118.5,
    lat: 24.9
  } } } });
  expect(page.data.form.address).toBe('测试收货地址');
  expect(page.data.form.detail_address).toBe('3号楼2单元601室');

  page.goToEdit({ currentTarget: { dataset: { address: {
    id: 6,
    full_address: '旧地图地点',
    detail_address: '旧地点名称',
    lng: 118.5,
    lat: 24.9
  } } } });
  expect(page.data.form.address).toBe('旧地图地点');
  expect(page.data.form.detail_address).toBe('');
});

test('refreshing an edited address updates the address used at checkout', () => {
  const page = loadPage('pages/address/address');
  const requestSpy = jest.spyOn(getApp(), 'request');
  page.setData({ selectedAddressId: 5 });
  getApp().globalData.selectedAddress = { id: 5, address: '旧收货地址' };
  page.loadAddresses();
  requestSpy.mock.calls[0][0].success({ data: { addresses: [{
    id: 5,
    receiver_name: '测试用户',
    receiver_phone: '13900000000',
    full_address: '测试收货地址 3号楼2单元601室',
    detail_address: '3号楼2单元601室',
    lng: '118.5',
    lat: '24.9'
  }] } });
  expect(getApp().globalData.selectedAddress.address).toBe('测试收货地址 3号楼2单元601室');
  requestSpy.mockRestore();
});

test('denying permission before save never sends recipient details', () => {
  const page = loadPage('pages/address/address');
  const requestSpy = jest.spyOn(getApp(), 'request');
  page.goToAdd();
  page.setData({ form: { ...page.data.form, receiver_name: '测试用户',
    receiver_phone: '13900000000', address: '测试收货地址', detail_address: '3号楼',
    lng: 118.5, lat: 24.9 } });
  page.saveAddress();
  wx.getPrivacySetting.mock.calls[0][0].success({ needAuthorization: true });
  wx.requirePrivacyAuthorize.mock.calls[0][0].fail();
  expect(requestSpy).not.toHaveBeenCalled();
  requestSpy.mockRestore();
});
