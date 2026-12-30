-- Migrasi: tabel barcode produk (mendukung banyak barcode per produk).
CREATE TABLE IF NOT EXISTS product_barcodes (
    id_barcode SERIAL PRIMARY KEY,
    id_product INT NOT NULL REFERENCES products(id_product) ON DELETE CASCADE,
    barcode VARCHAR(64) UNIQUE NOT NULL,
    label VARCHAR(50),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_product_barcodes_product ON product_barcodes(id_product);
