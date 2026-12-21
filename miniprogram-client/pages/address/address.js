const app = getApp();
const { hidePrivateShareMenu } = require('../../utils/share');

function emptyForm() {
  return {
    id: null,
    receiver_name: '',
    receiver_phone: '',
    address: '',
    full_address: '',
    detail_address: '',
    name: '',
    lng: null,
    lat: null,
    is_default: false
  };
}

function normalizeAddress(address) {
  const addressText = address.address || address.full_address || address.detail_address || '';
  return {
    ...address,
    address: addressText,
    full_address: address.full_address || addressText,
    detail_address: address.detail_address || addressText,
    lng: address.lng === 'None' ? null : address.lng,
    lat: address.lat === 'None' ? null : address.lat
  };
}

function buildAddressText(location) {
  const name = location.name || '';
  const address = location.address || '';
  if (address && name && address.indexOf(name) === -1) {
    return `${address}${name}`;
  }
  return address || name;
}

function splitAddress(address) {
  const full = address.full_address || address.address || address.detail_address || '';
  const detail = address.detail_address || '';
  const suffix = ` ${detail}`;
  if (detail && full.endsWith(suffix)) {
    return { mapAddress: full.slice(0, -suffix.length), detailAddress: detail };
  }
  // 旧记录的 detail_address 存的是地图地点名称，不是楼栋门牌。
  return { mapAddress: full, detailAddress: '' };
}

Page({
  data: {
    addresses: [],
    selectedAddressId: null,
    mode: 'list',
    editingAddress: null,
    form: emptyForm(),
    canSelect: false
  },

  onLoad(options) {
    this.setData({
      canSelect: options.canSelect === 'true',
      selectedAddressId: options.selectedId ? parseInt(options.selectedId) : null
    });
    this.loadAddresses();
  },

  onShow() {
    hidePrivateShareMenu();
  },

  onUnload() {
    this._privacyRequestId = (this._privacyRequestId || 0) + 1;
    this._locationRequestId = (this._locationRequestId || 0) + 1;
  },

  loadAddresses() {
    app.request({
      url: '/client/addresses',
      success: (res) => {
        if (res.data && res.data.addresses) {
          const addresses = res.data.addresses.map(normalizeAddress);
          this.setData({ addresses });
          const selected = addresses.find(a => a.id === this.data.selectedAddressId)
            || addresses.find(a => a.is_default) || addresses[0] || null;
          this.setData({ selectedAddressId: selected ? selected.id : null });
          app.globalData.selectedAddress = selected;
        }
      }
    });
  },

  goToAdd() {
    this._privacyRequestId = (this._privacyRequestId || 0) + 1;
    this._privacyAuthorizing = false;
    this.setData({ mode: 'add', form: emptyForm() });
  },

  goToEdit(e) {
    const address = normalizeAddress(e.currentTarget.dataset.address);
    const { mapAddress, detailAddress } = splitAddress(address);
    this._privacyRequestId = (this._privacyRequestId || 0) + 1;
    this._privacyAuthorizing = false;
    this.setData({
      mode: 'edit',
      form: {
        id: address.id,
        receiver_name: address.receiver_name,
        receiver_phone: address.receiver_phone,
        address: mapAddress,
        full_address: address.full_address || address.address,
        detail_address: detailAddress,
        name: '',
        lng: address.lng,
        lat: address.lat,
        is_default: address.is_default
      }
    });
  },

  selectAddress(e) {
    if (this.data.canSelect) {
      const address = normalizeAddress(e.currentTarget.dataset.address);
      app.globalData.selectedAddress = address;
      wx.navigateBack();
    }
  },

  deleteAddress(e) {
    const id = e.currentTarget.dataset.id;
    wx.showModal({
      title: '提示',
      content: '确定要删除这个地址吗？',
      success: (res) => {
        if (res.confirm) {
          app.request({
            url: `/client/addresses/${id}`,
            method: 'DELETE',
            success: () => {
              wx.showToast({ title: '删除成功', icon: 'success' });
              this.loadAddresses();
            }
          });
        }
      }
    });
  },

  setDefault(e) {
    const id = e.currentTarget.dataset.id;
    app.request({
      url: `/client/addresses/${id}/default`,
      method: 'POST',
      success: () => {
        wx.showToast({ title: '设置成功', icon: 'success' });
        this.loadAddresses();
      }
    });
  },

  onInput(e) {
    const field = e.currentTarget.dataset.field;
    this.setData({
      [`form.${field}`]: e.detail.value
    });
  },

  authorizePrivacy(onAuthorized) {
    if (this._privacyAuthorizing) return;
    this._privacyAuthorizing = true;
    const requestId = (this._privacyRequestId || 0) + 1;
    this._privacyRequestId = requestId;
    const finish = (authorized) => {
      if (this._privacyRequestId !== requestId) return;
      this._privacyAuthorizing = false;
      if (authorized) onAuthorized();
      else wx.showToast({ title: '同意隐私指引后可使用收货地址', icon: 'none' });
    };
    const requestAuthorization = () => {
      if (this._privacyRequestId !== requestId) return;
      if (typeof wx.requirePrivacyAuthorize !== 'function') {
        this._privacyAuthorizing = false;
        wx.showToast({ title: '请升级微信后重试', icon: 'none' });
        return;
      }
      wx.requirePrivacyAuthorize({
        success: () => finish(true),
        fail: () => finish(false)
      });
    };
    if (typeof wx.getPrivacySetting !== 'function') {
      requestAuthorization();
      return;
    }
    wx.getPrivacySetting({
      success: (setting) => {
        if (this._privacyRequestId !== requestId) return;
        if (setting && setting.needAuthorization === false) finish(true);
        else requestAuthorization();
      },
      fail: requestAuthorization
    });
  },

  chooseLocation() {
    this.authorizePrivacy(() => this.startLocationPicker());
  },

  startLocationPicker() {
    if (this.data.mode !== 'add' && this.data.mode !== 'edit') return;
    if (this._locationPicking) return;
    this._locationPicking = true;
    const requestId = (this._locationRequestId || 0) + 1;
    this._locationRequestId = requestId;
    const isCurrent = () => this._locationRequestId === requestId &&
      (this.data.mode === 'add' || this.data.mode === 'edit');
    wx.showLoading({ title: '正在获取附近区域...', mask: true });

    const openPicker = (location) => {
      wx.hideLoading();
      if (!isCurrent()) {
        this._locationPicking = false;
        return;
      }
      const latitude = location && location.latitude;
      const longitude = location && location.longitude;
      const hasCoordinates = location && Number.isFinite(latitude) && Number.isFinite(longitude)
        && Math.abs(latitude) <= 90 && Math.abs(longitude) <= 180;
      wx.chooseLocation({
        ...(hasCoordinates ? { latitude, longitude } : {}),
        success: (res) => {
          if (!isCurrent()) {
            this._locationPicking = false;
            return;
          }
          const addressText = buildAddressText(res);
          this.setData({
            'form.address': addressText,
            'form.full_address': addressText,
            'form.detail_address': '',
            'form.name': res.name || '',
            'form.lng': res.longitude,
            'form.lat': res.latitude
          });
          this._locationPicking = false;
        },
        fail: (error) => {
          if (!isCurrent()) return;
          this._locationPicking = false;
          const cancelled = /cancel/i.test((error && error.errMsg) || '');
          wx.showToast({ title: cancelled ? '未选择位置' : '地图打开失败，请检查定位权限', icon: 'none' });
        }
      });
    };

    if (typeof wx.getFuzzyLocation !== 'function') {
      openPicker();
      return;
    }
    wx.getFuzzyLocation({
      type: 'gcj02',
      success: (location) => openPicker(location),
      fail: () => openPicker()
    });
  },

  toggleDefault() {
    this.setData({
      'form.is_default': !this.data.form.is_default
    });
  },

  saveAddress() {
    if (this.data.mode !== 'add' && this.data.mode !== 'edit') return;
    const form = this.data.form;
    if (!form.receiver_name) {
      wx.showToast({ title: '请输入收货人姓名', icon: 'none' });
      return;
    }
    if (!form.receiver_phone) {
      wx.showToast({ title: '请输入联系电话', icon: 'none' });
      return;
    }
    if (!form.address) {
      wx.showToast({ title: '请选择收货地址', icon: 'none' });
      return;
    }
    if (form.lng === null || form.lat === null) {
      wx.showToast({ title: '请选择带定位的收货地址', icon: 'none' });
      return;
    }
    const detailAddress = (form.detail_address || '').trim();
    if (!detailAddress) {
      wx.showToast({ title: '请填写楼栋门牌号', icon: 'none' });
      return;
    }

    const fullAddress = `${form.address.trim()} ${detailAddress}`;

    const url = this.data.mode === 'add' ? '/client/addresses' : `/client/addresses/${form.id}`;
    const method = this.data.mode === 'add' ? 'POST' : 'PUT';

    this.authorizePrivacy(() => {
      app.request({
        url,
        method,
        data: {
          ...form,
          address: fullAddress,
          full_address: fullAddress,
          detail_address: detailAddress
        },
        success: () => {
          wx.showToast({ title: this.data.mode === 'add' ? '添加成功' : '修改成功', icon: 'success' });
          this.setData({ mode: 'list', form: emptyForm() });
          this.loadAddresses();
        }
      });
    });
  },

  goBack() {
    this._privacyRequestId = (this._privacyRequestId || 0) + 1;
    this._locationRequestId = (this._locationRequestId || 0) + 1;
    this._privacyAuthorizing = false;
    this._locationPicking = false;
    wx.hideLoading();
    this.setData({ mode: 'list', form: emptyForm() });
  }
});
