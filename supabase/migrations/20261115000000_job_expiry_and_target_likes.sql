ALTER TABLE tsun_controller.jobs ADD COLUMN IF NOT EXISTS expires_at double precision;
ALTER TABLE tsun_controller.jobs ADD COLUMN IF NOT EXISTS target_likes integer DEFAULT 0;