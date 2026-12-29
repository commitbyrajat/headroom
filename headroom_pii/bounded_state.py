"""Atomic per-owner capacity and retention for encrypted Redis state."""

STORE_ITEM = """
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', ARGV[3])
if redis.call('EXISTS', KEYS[1]) == 0 and
   redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[4]) then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
redis.call('ZADD', KEYS[2], ARGV[3] + ARGV[2], KEYS[1])
local retention = tonumber(ARGV[2]) + 60
if redis.call('TTL', KEYS[2]) < retention then
  redis.call('EXPIRE', KEYS[2], retention)
end
return 1
"""
