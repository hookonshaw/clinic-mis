-- A genuine additive schema migration: all rows from version 001 survive unchanged.
ALTER TABLE clinic.appointments ADD COLUMN reason_for_visit text;
