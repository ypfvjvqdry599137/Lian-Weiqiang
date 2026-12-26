function isMorningDelivery(schedule) {
  if (!schedule || !schedule.enabled) return false;
  if (typeof schedule.requires_cutoff_notice === 'boolean') {
    return schedule.requires_cutoff_notice;
  }
  if (typeof schedule.is_scheduled_morning === 'boolean') {
    return schedule.is_scheduled_morning;
  }
  // Compatible with servers that only return the dated delivery promise.
  return /^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}/.test(schedule.promise || '');
}

module.exports = { isMorningDelivery };
