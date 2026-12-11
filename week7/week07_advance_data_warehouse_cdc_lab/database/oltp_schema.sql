CREATE TABLE IF NOT EXISTS customers (
  customer_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  customer_name VARCHAR(150) NOT NULL,
  phone VARCHAR(30) NOT NULL UNIQUE,
  city VARCHAR(100) NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS loan_products (
  product_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  product_code VARCHAR(30) NOT NULL UNIQUE,
  product_name VARCHAR(100) NOT NULL,
  annual_interest_rate NUMERIC(5,2) NOT NULL CHECK (annual_interest_rate >= 0),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS loan_applications (
  loan_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  application_number VARCHAR(50) NOT NULL UNIQUE,
  customer_id BIGINT NOT NULL REFERENCES customers(customer_id),
  product_id BIGINT NOT NULL REFERENCES loan_products(product_id),
  loan_amount NUMERIC(15,2) NOT NULL CHECK (loan_amount > 0),
  tenor_months INTEGER NOT NULL CHECK (tenor_months BETWEEN 1 AND 120),
  loan_purpose TEXT NOT NULL,
  loan_status VARCHAR(20) NOT NULL DEFAULT 'PENDING'
    CHECK (loan_status IN ('PENDING','APPROVED','REJECTED','DISBURSED','CANCELLED')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS loan_status_history (
  status_event_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  loan_id BIGINT NOT NULL REFERENCES loan_applications(loan_id),
  old_status VARCHAR(20),
  new_status VARCHAR(20) NOT NULL,
  changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  changed_by VARCHAR(100) NOT NULL DEFAULT 'demo_admin'
);

CREATE INDEX IF NOT EXISTS ix_loan_created_at ON loan_applications(created_at);
CREATE INDEX IF NOT EXISTS ix_loan_updated_at ON loan_applications(updated_at);
CREATE INDEX IF NOT EXISTS ix_loan_customer ON loan_applications(customer_id);
CREATE INDEX IF NOT EXISTS ix_status_changed_at ON loan_status_history(changed_at);
-- Foreign-key lookups (loan deletion, history joins, product checks).
CREATE INDEX IF NOT EXISTS ix_status_loan ON loan_status_history(loan_id);
CREATE INDEX IF NOT EXISTS ix_loan_product ON loan_applications(product_id);

 INSERT INTO loan_products(product_code,product_name,annual_interest_rate) VALUES
  ('PERSONAL','Personal Loan',12.50),('BUSINESS','Business Loan',10.50),
  ('HOME','Home Loan',8.50),('VEHICLE','Vehicle Loan',9.75)
 ON CONFLICT(product_code) DO NOTHING;
