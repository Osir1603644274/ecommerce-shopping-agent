package com.example.locallife.integration;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.apache.kafka.clients.consumer.*;
import org.apache.kafka.common.TopicPartition;
import org.apache.kafka.common.serialization.ByteArrayDeserializer;
import org.apache.rocketmq.client.producer.*;
import org.apache.rocketmq.common.message.Message;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.time.Duration;
import java.util.*;
import java.io.*;
import java.util.zip.*;

/** Offline, opt-in archive/bridge. Never commits or resets any original Kafka group. */
public final class KafkaRocketMigration {
    private static final ObjectMapper JSON=new ObjectMapper().findAndRegisterModules();
    private static String required(Map<String,String> args,String key){String v=args.get(key);if(v==null||v.isBlank())throw new IllegalArgumentException(key);return v;}
    public static void main(String[] args) throws Exception{
        Map<String,String> options=new HashMap<>();for(int i=0;i<args.length;i+=2)options.put(args[i],args[i+1]);
        String mode=required(options,"--mode");Path archive=Path.of(required(options,"--archive"));
        if(mode.equals("snapshot"))snapshot(options,archive);
        else if(mode.equals("publish"))publish(options,archive);
        else throw new IllegalArgumentException("snapshot or publish required");
    }
    static void snapshot(Map<String,String> args,Path archive) throws Exception{
        if(Files.exists(archive))throw new IllegalStateException("archive already exists; never overwrite evidence");
        String topic=required(args,"--kafka-topic");Properties props=new Properties();
        props.put(ConsumerConfig.BOOTSTRAP_SERVERS_CONFIG,required(args,"--kafka"));
        props.put(ConsumerConfig.GROUP_ID_CONFIG,"offline-migration-"+UUID.randomUUID());props.put(ConsumerConfig.ENABLE_AUTO_COMMIT_CONFIG,"false");
        props.put(ConsumerConfig.KEY_DESERIALIZER_CLASS_CONFIG,ByteArrayDeserializer.class.getName());props.put(ConsumerConfig.VALUE_DESERIALIZER_CLASS_CONFIG,ByteArrayDeserializer.class.getName());
        props.put(ConsumerConfig.MAX_POLL_RECORDS_CONFIG,"200");props.put(ConsumerConfig.DEFAULT_API_TIMEOUT_MS_CONFIG,"15000");
        try(var consumer=new KafkaConsumer<byte[],byte[]>(props)){
            var partitions=consumer.partitionsFor(topic).stream().map(p->new TopicPartition(topic,p.partition())).toList();
            var start=consumer.beginningOffsets(partitions);var end=consumer.endOffsets(partitions);
            consumer.assign(partitions);for(var p:partitions)consumer.seek(p,start.get(p));
            long expected=partitions.stream().mapToLong(p->end.get(p)-start.get(p)).sum(),count=0,deadline=System.currentTimeMillis()+60000;
            List<String> boundaries=partitions.stream().map(p->p+":"+start.get(p)+".."+end.get(p)).toList();
            try(var out=new BufferedWriter(new OutputStreamWriter(new GZIPOutputStream(Files.newOutputStream(archive,StandardOpenOption.CREATE_NEW)),StandardCharsets.UTF_8))){
                while(partitions.stream().anyMatch(p->consumer.position(p)<end.get(p))){
                    if(System.currentTimeMillis()>deadline)throw new IllegalStateException("archive polling deadline; partial evidence retained");
                    for(var record:consumer.poll(Duration.ofMillis(300))){
                        var p=new TopicPartition(topic,record.partition());if(record.offset()>=end.get(p))continue;
                        var row=new LinkedHashMap<String,Object>();row.put("topic",topic);row.put("partition",record.partition());row.put("offset",record.offset());row.put("timestamp",record.timestamp());
                        row.put("keyBase64",record.key()==null?null:Base64.getEncoder().encodeToString(record.key()));
                        row.put("bodyBase64",record.value()==null?null:Base64.getEncoder().encodeToString(record.value()));
                        var headers=new ArrayList<Map<String,Object>>();for(var header:record.headers()){
                            var h=new LinkedHashMap<String,Object>();h.put("name",header.key());h.put("valueBase64",header.value()==null?null:Base64.getEncoder().encodeToString(header.value()));headers.add(h);
                        }
                        row.put("headers",headers);out.write(JSON.writeValueAsString(row));out.newLine();count++;
                    }
                }
            }
            Files.writeString(Path.of(archive+".manifest.json"),JSON.writerWithDefaultPrettyPrinter().writeValueAsString(Map.of("topic",topic,"boundaries",boundaries,"offsetSpan",expected,"records",count,"originalOffsetsChanged",false)));
            System.out.println("Archived "+count+" records; offset span "+expected+"; original groups unchanged.");
        }
    }
    static void publish(Map<String,String> args,Path archive) throws Exception{
        Path receipt=Path.of(archive+".rocket-receipts.jsonl");if(Files.exists(receipt))throw new IllegalStateException("existing receipt; inspect before a duplicate-safe rerun");
        var producer=new DefaultMQProducer("offline-domain-migration-"+UUID.randomUUID());producer.setNamesrvAddr(required(args,"--nameserver"));
        producer.setVipChannelEnabled(false);producer.setSendMsgTimeout(5000);producer.setRetryTimesWhenSendFailed(0);producer.start();
        long count=0;String topic=required(args,"--rocket-topic");
        try(var in=new BufferedReader(new InputStreamReader(new GZIPInputStream(Files.newInputStream(archive)),StandardCharsets.UTF_8));var out=Files.newBufferedWriter(receipt,StandardCharsets.UTF_8,StandardOpenOption.CREATE_NEW)){
            for(String line;(line=in.readLine())!=null;){
                var row=JSON.readTree(line);
                if(row.path("bodyBase64").isNull()){
                    out.write(JSON.writeValueAsString(Map.of("partition",row.path("partition").asInt(),"offset",row.path("offset").asLong(),"status","TOMBSTONE_ARCHIVED")));out.newLine();out.flush();continue;
                }
                byte[] body=Base64.getDecoder().decode(row.path("bodyBase64").asText());
                // Preserve the exact original envelope/payload bytes and logical ID.
                String eventId;
                try{var event=JSON.readValue(body,EventEnvelope.class);eventId=Objects.requireNonNull(event.id());}
                catch(Exception malformed){eventId=UUID.nameUUIDFromBytes((row.path("topic").asText()+"/"+row.path("partition").asInt()+"/"+row.path("offset").asLong()).getBytes(StandardCharsets.UTF_8)).toString();}
                var msg=new Message(topic,body);msg.setKeys(eventId);msg.setWaitStoreMsgOK(true);
                msg.putUserProperty("originalKafkaTopic",row.path("topic").asText());msg.putUserProperty("originalKafkaPartition",row.path("partition").asText());msg.putUserProperty("originalKafkaOffset",row.path("offset").asText());
                var sent=producer.send(msg);if(sent.getSendStatus()!=SendStatus.SEND_OK)throw new IllegalStateException("bridge send unresolved");
                out.write(JSON.writeValueAsString(Map.of("eventId",eventId,"partition",row.path("partition").asInt(),"offset",row.path("offset").asLong(),"rocketMessageId",sent.getMsgId(),"status",sent.getSendStatus().name())));out.newLine();out.flush();count++;
            }
        }finally{producer.shutdown();}
        System.out.println("Bridged "+count+" original envelopes with broker SEND_OK receipts.");
    }
}
