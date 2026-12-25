CREATE TABLE IF NOT EXISTS wechat_shipping_job (
    order_sn VARCHAR(32) NOT NULL PRIMARY KEY,
    status VARCHAR(16) NOT NULL DEFAULT 'queued',
    attempts INT NOT NULL DEFAULT 0,
    last_error VARCHAR(255) NULL,
    created_at DATETIME NOT NULL,
    last_attempt_at DATETIME NULL,
    next_attempt_at DATETIME NULL,
    synced_at DATETIME NULL,
    CONSTRAINT fk_wechat_shipping_job_order FOREIGN KEY (order_sn) REFERENCES order_master(order_sn)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
