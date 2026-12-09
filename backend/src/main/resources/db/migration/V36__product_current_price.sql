-- One current demo price per product. Historical order_item snapshots are untouched.
ALTER TABLE product ADD COLUMN price_minor BIGINT NULL;

UPDATE product p LEFT JOIN product_local_offer o ON o.product_id=p.id
SET p.price_minor=CASE
    WHEN o.price_minor>0 THEN o.price_minor
    WHEN p.snapshot_price_minor>0 THEN p.snapshot_price_minor
    WHEN p.title REGEXP '贴纸|贴画|输入法|键盘.*皮肤' THEN 590
    WHEN p.category_l3='笔记本/记事本' THEN 1290
    WHEN p.title REGEXP '钢化膜|镜头膜|镜头贴|手机膜' OR p.category_l3 IN ('手机保护膜','手机镜头保护膜') THEN 990
    WHEN p.title REGEXP '挂绳|手机链|表带|耳机套|模型机' THEN 1900
    WHEN p.category_l3 IN ('手机壳配件','耳机配件','手机配件','手机挂件','平板配件','智能设备配件','数码配件','二手手机配件') THEN 2900
    WHEN p.category_l3 IN ('笔记本配件','手机装饰贴') THEN 990
    WHEN p.category_l3='数据线/充电线' THEN 1900
    WHEN p.category_l3 IN ('手机支架','车载手机支架','数码收纳用品') THEN 2900
    WHEN p.category_l3 IN ('数码存储设备','电池与充电器','USB接口设备','USB配件','其他配件','影音设备配件') THEN 3900
    WHEN p.category_l3='移动电源' THEN 7900
    WHEN p.category_l3 IN ('耳机/麦克风','耳机与耳麦','电动车摩托车头盔耳机','便携视听设备') THEN 9900
    WHEN p.category_l3='平板电脑' THEN 249900
    WHEN p.category_l3='组装电脑' THEN 399900
    WHEN p.category_l3='电脑配件' AND p.title REGEXP '显卡' THEN 249900
    WHEN p.category_l3='电脑配件' THEN 9900
    WHEN p.category_l3='键盘/鼠标' THEN 6900
    WHEN p.category_l3 IN ('智能手表设备','智能手环设备','智能监控摄像头','智能警报设备','网络机顶盒设备','三脚支架/云台装置') THEN 19900
    WHEN p.category_l3 IN ('移动网络设备','其他网络设备','智能音箱设备','音箱设备','音响设备','喊话设备/扩音设备') THEN 12900
    WHEN p.category_l3 IN ('手机散热设备','摄影摄像配件','相机镜头配件','手机镜头配件','游戏设备及配件','其他音视频产品') THEN 5900
    WHEN p.category_l3='数码相机' THEN 39900
    WHEN p.category_l3='扫描笔' THEN 19900
    WHEN p.category_l3='其他教育设备' THEN 149900
    WHEN p.category_l3='新入网手机号服务' THEN 2900
    WHEN CONCAT(p.title,' ',p.category_l3) REGEXP '手机壳|保护套|手机膜|数据线' THEN 1900
    WHEN CONCAT(p.title,' ',p.category_l3) REGEXP '手指滑板|玩具' THEN 2900
    WHEN CONCAT(p.title,' ',p.category_l3) REGEXP '雨伞|折叠伞|晴雨伞' THEN 2900
    WHEN CONCAT(p.title,' ',p.category_l3) REGEXP '可乐|汽水|矿泉水|饮料' THEN 500
    WHEN CONCAT(p.title,' ',p.category_l3) REGEXP '笔记本电脑|台式电脑' THEN 399900
    WHEN CONCAT(p.title,' ',p.category_l3) REGEXP '手机|iPhone|iphone' THEN 199900
    WHEN CONCAT(p.title,' ',p.category_l3) REGEXP '滑板' THEN 19900
    WHEN CONCAT(p.title,' ',p.category_l3) REGEXP '保温杯|水杯' THEN 3900
    WHEN CONCAT(p.title,' ',p.category_l3) REGEXP '书籍|教材|图书' THEN 2900
    ELSE 9900 END,
    p.currency='CNY',
    p.entity_version=GREATEST(p.entity_version,COALESCE(o.version,0))+1;

CREATE INDEX idx_product_current_price ON product(price_minor);
