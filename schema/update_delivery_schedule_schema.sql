-- Daily cutoff settings are created by db.create_all after restart.
-- Snapshot the delivery promise at payment so later setting changes do not rewrite existing orders.
SET @add_delivery_promise = IF(
    (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE()
     AND TABLE_NAME = 'order_master' AND COLUMN_NAME = 'delivery_promise') = 0,
    'ALTER TABLE order_master ADD COLUMN delivery_promise VARCHAR(100) NULL', 'SELECT 1');
PREPARE stmt FROM @add_delivery_promise; EXECUTE stmt; DEALLOCATE PREPARE stmt;
