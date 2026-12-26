CREATE TABLE IF NOT EXISTS order_customer_hidden (
    order_sn VARCHAR(32) NOT NULL PRIMARY KEY,
    hidden_at DATETIME NOT NULL,
    CONSTRAINT fk_order_customer_hidden_order FOREIGN KEY (order_sn) REFERENCES order_master(order_sn)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
