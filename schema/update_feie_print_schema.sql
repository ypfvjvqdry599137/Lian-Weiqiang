CREATE TABLE IF NOT EXISTS order_print_job (
    order_sn VARCHAR(32) NOT NULL PRIMARY KEY,
    printer_sn VARCHAR(32) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'queued',
    feie_order_id VARCHAR(100) NULL,
    attempts INT NOT NULL DEFAULT 0,
    last_error VARCHAR(255) NULL,
    created_at DATETIME NOT NULL,
    sent_at DATETIME NULL,
    printed_at DATETIME NULL,
    next_check_at DATETIME NULL,
    CONSTRAINT fk_order_print_job_order FOREIGN KEY (order_sn) REFERENCES order_master(order_sn)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
