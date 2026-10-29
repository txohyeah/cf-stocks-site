ALTER TABLE stocks ADD COLUMN range_case_id INTEGER;
ALTER TABLE stocks ADD COLUMN range_method TEXT;
ALTER TABLE stocks ADD COLUMN range_basis TEXT;
ALTER TABLE stocks ADD COLUMN range_source TEXT;
ALTER TABLE stocks ADD COLUMN range_verified_at TEXT;
ALTER TABLE stocks ADD COLUMN range_stale_after TEXT;
UPDATE stocks SET range_source='manual';
