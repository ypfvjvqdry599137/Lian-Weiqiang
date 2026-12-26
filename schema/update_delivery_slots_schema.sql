-- Apply before restarting the backend so older databases accept the slot settings.
CREATE TABLE IF NOT EXISTS delivery_schedule (
    id INT PRIMARY KEY,
    is_enabled TINYINT(1) NOT NULL DEFAULT 0,
    cutoff_time VARCHAR(5) NOT NULL,
    morning_start VARCHAR(5) NOT NULL,
    morning_end VARCHAR(5) NOT NULL,
    updated_at DATETIME NULL
);

SET @ddl = IF((SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'delivery_schedule' AND COLUMN_NAME = 'slot_selection_enabled') = 0,
    'ALTER TABLE delivery_schedule ADD COLUMN slot_selection_enabled TINYINT(1) NOT NULL DEFAULT 0', 'SELECT 1');
PREPARE stmt FROM @ddl; EXECUTE stmt; DEALLOCATE PREPARE stmt;
SET @ddl = IF((SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'delivery_schedule' AND COLUMN_NAME = 'lead_minutes') = 0,
    'ALTER TABLE delivery_schedule ADD COLUMN lead_minutes INT NOT NULL DEFAULT 45', 'SELECT 1');
PREPARE stmt FROM @ddl; EXECUTE stmt; DEALLOCATE PREPARE stmt;
SET @ddl = IF((SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'delivery_schedule' AND COLUMN_NAME = 'morning_capacity') = 0,
    'ALTER TABLE delivery_schedule ADD COLUMN morning_capacity INT NOT NULL DEFAULT 0', 'SELECT 1');
PREPARE stmt FROM @ddl; EXECUTE stmt; DEALLOCATE PREPARE stmt;
SET @ddl = IF((SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'delivery_schedule' AND COLUMN_NAME = 'daytime_slots_json') = 0,
    'ALTER TABLE delivery_schedule ADD COLUMN daytime_slots_json TEXT NULL', 'SELECT 1');
PREPARE stmt FROM @ddl; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @ddl = IF((SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'order_master' AND COLUMN_NAME = 'delivery_slot_key') = 0,
    'ALTER TABLE order_master ADD COLUMN delivery_slot_key VARCHAR(32) NULL', 'SELECT 1');
PREPARE stmt FROM @ddl; EXECUTE stmt; DEALLOCATE PREPARE stmt;
SET @ddl = IF((SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'order_master' AND COLUMN_NAME = 'delivery_slot_reserved_until') = 0,
    'ALTER TABLE order_master ADD COLUMN delivery_slot_reserved_until DATETIME NULL', 'SELECT 1');
PREPARE stmt FROM @ddl; EXECUTE stmt; DEALLOCATE PREPARE stmt;
SET @index_exists = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'order_master' AND INDEX_NAME = 'ix_order_master_delivery_slot_key');
SET @ddl = IF(@index_exists = 0,
    'CREATE INDEX ix_order_master_delivery_slot_key ON order_master(delivery_slot_key)', 'SELECT 1');
PREPARE stmt FROM @ddl; EXECUTE stmt; DEALLOCATE PREPARE stmt;
