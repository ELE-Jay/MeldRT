#include <atomic>
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <initializer_list>

#include "esp_attr.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "lwip/sockets.h"

#ifdef TINYML_SERIAL_PEER
#include "driver/uart.h"
#endif

extern "C" {
#include "model_replay.h"
}

struct window_desc { unsigned due, kind, source, offset, hash; };
#include "window_inputs.h"

extern "C" void tinyml_switch(const void *task,unsigned core);

namespace {
enum Role { Other, Audio, Motion, Client, Server, Release };
constexpr unsigned max_edges=768, max_packets=20;
#ifdef TINYML_SERIAL_PEER
constexpr unsigned payload_size=16;
#else
constexpr unsigned payload_size=64;
#endif
constexpr unsigned packet_batches=5, first_packet_ms=4, packet_period_ms=20, motion_offset_ms=16;
constexpr unsigned udp_port=49168;

struct Edge { uint32_t us, role; };
struct ModelJob { uint32_t posted, dispatched; model_record output; };
struct Packet { unsigned char bytes[payload_size]; };
struct Transaction { uint32_t posted, started, received, returned; };
struct Trace { unsigned count, lost; Edge edges[max_edges]; };

std::atomic<TaskHandle_t> handles[6];
std::atomic<bool> tracing{false};
Trace traces[2];
ModelJob models[2];
Transaction packets[max_packets];
SemaphoreHandle_t finished;
#ifndef TINYML_SERIAL_PEER
int client_fd, server_fd;
sockaddr_in peer_address;
#endif
uint32_t origin, sequence;
unsigned burst;
bool has_motion;
#ifdef TINYML_SERIAL_PEER
unsigned serial_case;
#endif
const window_desc *model_inputs[2];

uint32_t stamp() { return static_cast<uint32_t>(esp_timer_get_time())-origin; }
TaskHandle_t handle(Role role) { return handles[role].load(std::memory_order_relaxed); }

void validate(bool ok, const char *reason) {
    if (!ok) { std::printf("TINY FAIL %s\n",reason); std::fflush(stdout); abort(); }
}

template <typename... Values>
void emit(const char *name, Values... values) {
    std::printf("TINY %s",name);
    for (unsigned long value : {static_cast<unsigned long>(values)...}) std::printf(" %lu",value);
    std::putchar('\n');
}

Packet payload(unsigned id) {
    Packet packet{};
    packet.bytes[0]=static_cast<unsigned char>(id);
    for (unsigned i=1;i<payload_size;++i) packet.bytes[i]=static_cast<unsigned char>(17*id+13*i);
#ifdef TINYML_SERIAL_PEER
    packet.bytes[0]=0xa5;
    packet.bytes[1]=0x5a;
    packet.bytes[2]=static_cast<unsigned char>(serial_case);
    packet.bytes[3]=static_cast<unsigned char>(id);
#endif
    return packet;
}

void model_worker(void *arg) {
    const unsigned i=static_cast<unsigned>(reinterpret_cast<uintptr_t>(arg));
    const window_desc &input=*model_inputs[i];
    for (;;) {
        ulTaskNotifyTake(pdTRUE,portMAX_DELAY);
        models[i].dispatched=stamp();
        replay_window(input.kind,tensor_bytes+input.offset,&models[i].output);
        xSemaphoreGive(finished);
    }
}

#ifndef TINYML_SERIAL_PEER
void echo_server(void *) {
    for (;;) {
        Packet packet{};
        sockaddr_in peer{};
        socklen_t length=sizeof peer;
        auto size=recvfrom(server_fd,&packet,sizeof packet,0,reinterpret_cast<sockaddr *>(&peer),&length);
        const auto received=stamp();
        const unsigned id=packet.bytes[0];
        auto expected=payload(id);
        validate(size==sizeof packet && id<max_packets &&
                 std::memcmp(&packet,&expected,sizeof packet)==0,"received payload");
        packets[id].received=received;
        validate(sendto(server_fd,&packet,sizeof packet,0,reinterpret_cast<sockaddr *>(&peer),length)==sizeof packet,
                 "UDP echo");
    }
}
#else
void discover_peer() {
    validate(uart_driver_install(UART_NUM_0,512,0,0,nullptr,0)==ESP_OK,"UART driver");
    std::puts("EXT SERIAL_READY");
    std::fflush(stdout);
    unsigned char ready=0;
    validate(uart_read_bytes(UART_NUM_0,&ready,1,pdMS_TO_TICKS(5000))==1 && ready=='+',
             "Serial peer handshake");
}
#endif

void io_client(void *) {
    for (;;) {
        ulTaskNotifyTake(pdFALSE,portMAX_DELAY);
        unsigned first=sequence;
        for (unsigned i=0;i<burst;++i) {
            unsigned id=first+i;
            auto packet=payload(id);
            Packet reply{};
            packets[id].started=stamp();
#ifdef TINYML_SERIAL_PEER
            if (uart_write_bytes(UART_NUM_0,&packet,sizeof packet)==sizeof packet &&
                uart_read_bytes(UART_NUM_0,&reply,sizeof reply,pdMS_TO_TICKS(45))==sizeof reply &&
                std::memcmp(&packet,&reply,sizeof packet)==0) {
                packets[id].returned=stamp();
            } else {
                uart_flush_input(UART_NUM_0);
            }
#else
            validate(sendto(client_fd,&packet,sizeof packet,0,reinterpret_cast<sockaddr *>(&peer_address),sizeof peer_address)==sizeof packet,
                     "UDP send");
            validate(recv(client_fd,&reply,sizeof reply,0)==sizeof reply &&
                     std::memcmp(&packet,&reply,sizeof packet)==0,"UDP reply");
            packets[id].returned=stamp();
#endif
        }
        sequence+=burst;
        xSemaphoreGive(finished);
    }
}

void create(Role role, TaskFunction_t entry, void *arg, unsigned priority, unsigned core) {
    TaskHandle_t task=nullptr;
    validate(xTaskCreatePinnedToCore(entry,"tinyml",4096,arg,priority,&task,core)==pdPASS,"task allocation");
    handles[role].store(task,std::memory_order_relaxed);
}

void wait_until(TickType_t &clock, unsigned &last, unsigned ms) {
    if (ms!=last) vTaskDelayUntil(&clock,pdMS_TO_TICKS(ms-last));
    last=ms;
}

void run(unsigned id, unsigned inference_jobs, unsigned batch,
         unsigned audio_index=0, unsigned motion_index=1) {
    model_inputs[0]=&jobs[1][audio_index];
    model_inputs[1]=&jobs[1][motion_index];
    has_motion=inference_jobs==2;
#ifdef TINYML_SERIAL_PEER
    serial_case=id;
#endif
    burst=batch; sequence=0;
    std::memset(traces,0,sizeof traces);
    std::memset(models,0,sizeof models);
    std::memset(packets,0,sizeof packets);
    // Main is pinned to CPU0. The report and both network workers stay there.
    // Only the motion thread's permitted core changes between build variants.
    create(Audio,model_worker,nullptr,3,0);
    if (has_motion) create(Motion,model_worker,reinterpret_cast<void *>(1),4,portNUM_PROCESSORS-1);
    create(Client,io_client,nullptr,8,0);
#ifndef TINYML_SERIAL_PEER
    create(Server,echo_server,nullptr,9,0);
#endif
    vTaskDelay(1); // Arm the server and place both inference workers in the native blocked state.
    origin=esp_timer_get_time();
    unsigned last=0;
    TickType_t clock=xTaskGetTickCount();
    tracing.store(true,std::memory_order_release);
    tinyml_switch(handle(Release),0);
    models[0].posted=stamp();
    xTaskNotifyGive(handle(Audio));
    for (unsigned b=0;b<packet_batches;++b) {
        if (b==1 && has_motion) {
            wait_until(clock,last,motion_offset_ms);
            models[1].posted=stamp();
            xTaskNotifyGive(handle(Motion));
        }
        wait_until(clock,last,first_packet_ms+b*packet_period_ms);
        const auto posted=stamp();
        for (unsigned i=0;i<burst;++i) packets[b*burst+i].posted=posted;
        xTaskNotifyGive(handle(Client));
    }
    for (unsigned i=0;i<packet_batches+inference_jobs;++i)
        validate(xSemaphoreTake(finished,pdMS_TO_TICKS(1000))==pdTRUE,"completion count");
    const auto end=stamp();
    tracing.store(false,std::memory_order_release);
    for (Role role : {Audio,Motion,Client,Server}) {
        if (auto task=handle(role)) vTaskDelete(task);
        handles[role].store(nullptr,std::memory_order_relaxed);
    }
    const auto &a=models[0].output;
    const auto &m=models[1].output;
    emit("CASE",id,portNUM_PROCESSORS,inference_jobs,batch,end);
    emit("MODEL",0,models[0].posted,models[0].dispatched,a.asc_start-origin,a.asc_end-origin,
         a.asc_batches,a.asc_input_hash,a.asc_out[0],a.asc_out[1],a.asc_out[2]);
    if (has_motion) {
        emit("MODEL",1,models[1].posted,models[1].dispatched,m.har_start-origin,m.har_end-origin,
             m.har_batches,m.har_input_hash,m.har_out_bits[0],m.har_out_bits[1],m.har_out_bits[2],
             m.har_out_bits[3],m.har_out_bits[4]);
    }
    for (unsigned i=0;i<packet_batches*burst;++i) {
        const auto &p=packets[i];
#ifdef TINYML_SERIAL_PEER
        emit("SERIAL",i,p.posted,p.started,p.received,p.returned);
#else
        emit("UDP",i,p.posted,p.started,p.received,p.returned);
#endif
    }
    for (unsigned c=0;c<portNUM_PROCESSORS;++c) {
        emit("CORE",c,traces[c].count,traces[c].lost);
        for (unsigned i=0;i<traces[c].count;++i)
            emit("SW",c,traces[c].edges[i].us,traces[c].edges[i].role);
    }
    emit("END",id);
    std::fflush(stdout);
    vTaskDelay(pdMS_TO_TICKS(10));
}
}

extern "C" void IRAM_ATTR tinyml_switch(const void *task,unsigned core) {
    if (!tracing.load(std::memory_order_acquire)) return;
    unsigned role=Other;
    for (unsigned i=Audio;i<=Release;++i) {
        if (handles[i].load(std::memory_order_relaxed)==task) { role=i; break; }
    }
    auto &trace=traces[core];
    if (trace.count && trace.edges[trace.count-1].role==role) return;
    if (trace.count==max_edges) { ++trace.lost; return; }
    const auto now=static_cast<uint32_t>(esp_timer_get_time())-origin;
    trace.edges[trace.count++]={now,role};
}

extern "C" void app_main() {
    validate(models_init(BOTH_MODELS)==0 && recorded_quantization_matches(RECORDED_ASC_SCALE,RECORDED_ASC_ZERO),
             "model allocation or input quantization");
#ifdef TINYML_SERIAL_PEER
    discover_peer();
#else
    validate(esp_netif_init()==ESP_OK,"lwIP startup");
    client_fd=socket(AF_INET,SOCK_DGRAM,IPPROTO_UDP);
    server_fd=socket(AF_INET,SOCK_DGRAM,IPPROTO_UDP);
    validate(client_fd>=0 && server_fd>=0,"socket allocation");
    peer_address.sin_family=AF_INET;
    peer_address.sin_port=htons(udp_port);
    peer_address.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
    validate(bind(server_fd,reinterpret_cast<sockaddr *>(&peer_address),sizeof peer_address)==0,"loopback bind");
    timeval timeout{1,0};
    validate(setsockopt(client_fd,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof timeout)==0,"receive timeout");
#endif
    finished=xSemaphoreCreateCounting(8,0);
    validate(finished!=nullptr,"completion semaphore");
    handles[Release].store(xTaskGetCurrentTaskHandle(),std::memory_order_relaxed);
    vTaskPrioritySet(nullptr,16);
#ifdef TINYML_SERIAL_SCALE
    run(0,2,2);
    run(1,2,3);
    run(2,2,2,3,2);
    run(3,2,3,3,2);
#else
    run(0,1,1);
    run(1,2,1);
    run(2,2,4);
#endif
    std::puts("TINY DONE");
    std::fflush(stdout);
}
