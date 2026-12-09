local stockKey = KEYS[1]
local buyersKey = KEYS[2]
local readyKey = KEYS[3]
local reservationKey = KEYS[4]

-- Lua execution is isolated, but runtime errors do not roll back earlier writes.
-- Validate queue and reservation types before decrementing any stock.
local reservationType = redis.call('TYPE', reservationKey).ok
if reservationType ~= 'none' and reservationType ~= 'hash' then
    return redis.error_reply('Invalid flash-sale queue or reservation key type')
end

if redis.call('EXISTS', readyKey) == 0 or redis.call('EXISTS', stockKey) == 0 then
    return 3
end

local stock = tonumber(redis.call('GET', stockKey))
if stock == nil or stock <= 0 then
    return 1
end

if redis.call('SISMEMBER', buyersKey, ARGV[2]) == 1 then
    return 2
end

redis.call('DECR', stockKey)
redis.call('SADD', buyersKey, ARGV[2])
redis.call('HSET', reservationKey, ARGV[2], ARGV[1])
-- MySQL request outbox is committed before any RocketMQ send. No queue write in Lua.
return 0
