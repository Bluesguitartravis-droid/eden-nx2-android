// SPDX-License-Identifier: GPL-3.0-or-later
// Eden NX2: can the Hexagon NPU (Qualcomm QNN HTP) start inside Eden's process?
// Milestone 1 of the NPU-upscaling experiment (scripts/apply-nx2-npu-probe.py).
//
// EDEN_NX2_NPU_PROBE=1 (read when a game starts): on a background thread, load Qualcomm's QNN
// HTP runtime that the build put next to Eden's own native libraries, open the HTP in an
// unsigned process domain (as apps must), create a device and an empty context, set a power
// vote, then free everything. Every step is logged as "NX2_NPU ...". Nothing else uses the NPU.
// The FastRPC and linker-namespace handling follows Winlator-NeuralScale's fsr4_qnn.c
// (GPL-3.0-or-later).

#include <atomic>
#include <chrono>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <thread>

#include "common/common_types.h"
#include "common/logging.h"

#if defined(__ANDROID__) && defined(__aarch64__)

#include <android/dlext.h>
#include <cerrno>
#include <dlfcn.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include "common/nx2_qnn_abi.h"

namespace Nx2NpuProbe {
namespace {

using Clock = std::chrono::steady_clock;

double MsSince(Clock::time_point start) {
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}

std::string OwnLibraryDir() {
    Dl_info info{};
    if (dladdr(reinterpret_cast<const void*>(&OwnLibraryDir), &info) == 0 || !info.dli_fname) {
        return {};
    }
    std::string path{info.dli_fname};
    const auto slash = path.rfind('/');
    return slash == std::string::npos ? std::string{} : path.substr(0, slash);
}

struct android_namespace_t* SphalNamespace() {
    // Ask the platform library itself: RTLD_DEFAULT finds Eden's own symbol of that name first
    // (libadrenotools keeps a function pointer called android_get_exported_namespace), and
    // calling that data crashed build 321.
    using GetExported = struct android_namespace_t* (*)(const char*);
    GetExported get = nullptr;
    for (const char* name : {"libdl_android.so", "/system/lib64/libdl_android.so"}) {
        if (void* const dl = dlopen(name, RTLD_NOW | RTLD_LOCAL)) {
            get = reinterpret_cast<GetExported>(dlsym(dl, "android_get_exported_namespace"));
            if (get) {
                break;
            }
        }
    }
    LOG_INFO(HW_GPU, "NX2_NPU android_get_exported_namespace: {}", get ? "found" : "not found");
    return get ? get("sphal") : nullptr;
}

void* OpenIn(struct android_namespace_t* ns, const char* path, int flags) {
    if (!ns) {
        return nullptr;
    }
    android_dlextinfo ext{};
    ext.flags = ANDROID_DLEXT_USE_NAMESPACE;
    ext.library_namespace = ns;
    return android_dlopen_ext(path, flags, &ext);
}

void QnnLog(const char* fmt, uint32_t level, uint64_t, va_list args) {
    if (level > QNN_LOG_LEVEL_INFO) {
        return;
    }
    char line[512];
    std::vsnprintf(line, sizeof(line), fmt, args);
    LOG_INFO(HW_GPU, "NX2_NPU qnn[{}]: {}", level, line);
}

void Run() {
    const auto start = Clock::now();
    const std::string dir = OwnLibraryDir();
    LOG_INFO(HW_GPU, "NX2_NPU probe start, native library folder {}", dir);

    // The DSP loads the HTP skeleton through the FastRPC file system: our folder first.
    const std::string adsp = dir + ";/vendor/dsp/cdsp;/vendor/lib/rfsa/adsp;/system/lib/rfsa/adsp;/dsp";
    setenv("ADSP_LIBRARY_PATH", adsp.c_str(), 1);
    for (const char* name : {"libQnnHtp.so", "libQnnHtpV79Stub.so", "libQnnHtpV79Skel.so",
                             "libQnnSystem.so"}) {
        const std::string path = dir + "/" + name;
        LOG_INFO(HW_GPU, "NX2_NPU file {}: {}", name, access(path.c_str(), R_OK) == 0 ? "present" : "MISSING");
    }

    struct android_namespace_t* const sphal = SphalNamespace();
    LOG_INFO(HW_GPU, "NX2_NPU sphal namespace: {}", sphal ? "yes" : "no");

    void* cdsp = OpenIn(sphal, "libcdsprpc.so", RTLD_NOW | RTLD_GLOBAL);
    if (!cdsp) {
        cdsp = dlopen("libcdsprpc.so", RTLD_NOW | RTLD_GLOBAL);
    }
    LOG_INFO(HW_GPU, "NX2_NPU libcdsprpc.so: {}", cdsp ? "loaded" : dlerror());
    if (cdsp) {
        using Control = int (*)(uint32_t, void*, uint32_t);
        // remote.h: remote_handle_control(DSPRPC_GET_DSP_INFO = 2, remote_dsp_capability) asks the
        // DSP what it supports; attribute 0 = DOMAIN_SUPPORT, 1 = UNSIGNED_PD_SUPPORT,
        // 5 = ARCH_VER (CDSP = domain 3).
        if (Dl_info where{}; dladdr(dlsym(cdsp, "remote_handle_control"), &where) && where.dli_fname) {
            LOG_INFO(HW_GPU, "NX2_NPU libcdsprpc.so is {}", where.dli_fname);
        }
        // Can this process open the FastRPC device nodes at all (permissions on this ROM)?
        for (const char* node : {"/dev/fastrpc-cdsp", "/dev/fastrpc-cdsp-secure", "/dev/fastrpc-adsp",
                                 "/dev/fastrpc-adsp-secure", "/dev/fastrpc-cdsp1", "/dev/adsprpc-smd",
                                 "/dev/adsprpc-smd-secure", "/dev/fastrpc-cdsp1-secure"}) {
            struct stat st{};
            const int stat_rc = ::stat(node, &st);
            const int stat_errno = errno;
            const int fd = ::open(node, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
            const int open_errno = errno;
            LOG_INFO(HW_GPU, "NX2_NPU {}: stat {} (mode {:o} uid {} gid {}), open {}", node,
                     stat_rc == 0 ? "ok" : std::strerror(stat_errno), st.st_mode & 07777, st.st_uid,
                     st.st_gid, fd >= 0 ? "ok" : std::strerror(open_errno));
            if (fd >= 0) {
                ::close(fd);
            }
        }
        if (auto handle_control = reinterpret_cast<Control>(dlsym(cdsp, "remote_handle_control"))) {
            for (uint32_t domain = 0; domain < 6; ++domain) {
                for (const uint32_t attribute : {0U, 1U}) {
                    struct {
                        uint32_t domain;
                        uint32_t attribute_id;
                        uint32_t capability;
                    } info{domain, attribute, 0xFFFFFFFFU};
                    const int rc = handle_control(2U, &info, sizeof(info));
                    LOG_INFO(HW_GPU, "NX2_NPU DSP info domain {} attribute {}: rc={} capability={:#x}",
                             domain, attribute, rc, info.capability);
                }
            }
        }
        // remote_session_control(DSPRPC_CONTROL_UNSIGNED_MODULE = 2,
        //                        remote_rpc_control_unsigned_module{domain, enable})
        if (auto session_control = reinterpret_cast<Control>(dlsym(cdsp, "remote_session_control"))) {
            struct {
                int domain;
                int enable;
            } request{3, 1};
            LOG_INFO(HW_GPU, "NX2_NPU unsigned process domain request (session control): rc={}",
                     session_control(2U, &request, sizeof(request)));
        } else {
            LOG_INFO(HW_GPU, "NX2_NPU remote_session_control missing");
        }
    }

    const std::string htp_path = dir + "/libQnnHtp.so";
    void* htp = OpenIn(sphal, htp_path.c_str(), RTLD_NOW | RTLD_LOCAL);
    const char* htp_how = "sphal";
    if (!htp) {
        htp = dlopen(htp_path.c_str(), RTLD_NOW | RTLD_LOCAL);
        htp_how = "default namespace";
    }
    if (!htp) {
        LOG_ERROR(HW_GPU, "NX2_NPU dlopen libQnnHtp.so failed: {}", dlerror());
        return;
    }
    LOG_INFO(HW_GPU, "NX2_NPU libQnnHtp.so loaded ({}) at {:.1f} ms", htp_how, MsSince(start));

    using GetProviders = Qnn_ErrorHandle_t (*)(const QnnInterface_t***, uint32_t*);
    const auto get_providers = reinterpret_cast<GetProviders>(dlsym(htp, "QnnInterface_getProviders"));
    const QnnInterface_t** providers = nullptr;
    uint32_t count = 0;
    if (!get_providers || get_providers(&providers, &count) != QNN_SUCCESS_CODE || count == 0) {
        LOG_ERROR(HW_GPU, "NX2_NPU QnnInterface_getProviders failed");
        return;
    }
    const QnnInterface_ImplV2_36_t* q = nullptr;
    for (uint32_t i = 0; i < count; ++i) {
        const QnnInterface_t* const p = providers[i];
        if (!p) {
            continue;
        }
        LOG_INFO(HW_GPU, "NX2_NPU provider {} '{}' backend {} core API {}.{}.{}", i,
                 p->providerName ? p->providerName : "?", p->backendId,
                 p->apiVersion.coreApiVersion.major, p->apiVersion.coreApiVersion.minor,
                 p->apiVersion.coreApiVersion.patch);
        if (!q && p->apiVersion.coreApiVersion.major == 2 && p->apiVersion.coreApiVersion.minor >= 36) {
            q = &p->v2_36;
        }
    }
    if (!q || !q->backendCreate || !q->deviceCreate || !q->contextCreate) {
        LOG_ERROR(HW_GPU, "NX2_NPU no usable QNN 2.36+ interface");
        return;
    }

    Qnn_LogHandle_t logger = nullptr;
    if (q->logCreate) {
        q->logCreate(QnnLog, QNN_LOG_LEVEL_INFO, &logger);
    }
    Qnn_BackendHandle_t backend = nullptr;
    auto t = Clock::now();
    Qnn_ErrorHandle_t rc = q->backendCreate(logger, nullptr, &backend);
    LOG_INFO(HW_GPU, "NX2_NPU backendCreate rc={:#x} in {:.1f} ms", static_cast<u64>(rc), MsSince(t));
    if (rc != QNN_SUCCESS_CODE || !backend) {
        return;
    }

    Qnn_DeviceHandle_t device = nullptr;
    for (uint32_t device_id = 0; device_id < 4 && !device; ++device_id) {
        QnnHtpDevice_CustomConfig_t pd{};
        pd.option = QNN_HTP_DEVICE_CONFIG_OPTION_SIGNEDPD;
        pd.useSignedProcessDomain.deviceId = device_id;
        pd.useSignedProcessDomain.useSignedProcessDomain = false;
        QnnDevice_Config_t device_config{};
        device_config.option = QNN_DEVICE_CONFIG_OPTION_CUSTOM;
        device_config.customConfig = &pd;
        const QnnDevice_Config_t* device_configs[] = {&device_config, nullptr};
        t = Clock::now();
        rc = q->deviceCreate(logger, device_configs, &device);
        LOG_INFO(HW_GPU, "NX2_NPU deviceCreate (unsigned PD, device {}) rc={:#x} in {:.1f} ms", device_id,
                 static_cast<u64>(rc), MsSince(t));
        if (rc != QNN_SUCCESS_CODE) {
            device = nullptr;
        }
    }
    if (rc != QNN_SUCCESS_CODE || !device) {
        device = nullptr;
        t = Clock::now();
        rc = q->deviceCreate(logger, nullptr, &device);
        LOG_INFO(HW_GPU, "NX2_NPU deviceCreate (default) rc={:#x} in {:.1f} ms", static_cast<u64>(rc), MsSince(t));
    }

    if (rc == QNN_SUCCESS_CODE && device) {
        const QnnHtpDevice_Infrastructure_t* infra = nullptr;
        if (q->deviceGetInfrastructure && q->deviceGetInfrastructure(&infra) == QNN_SUCCESS_CODE && infra &&
            infra->infraType == QNN_HTP_DEVICE_INFRA_TYPE_PERF && infra->perfInfra.createPowerConfigId) {
            uint32_t power_id = 0;
            const auto prc = infra->perfInfra.createPowerConfigId(0, 0, &power_id);
            LOG_INFO(HW_GPU, "NX2_NPU power config id rc={:#x} id={}", static_cast<u64>(prc), power_id);
            if (prc == QNN_SUCCESS_CODE && infra->perfInfra.destroyPowerConfigId) {
                infra->perfInfra.destroyPowerConfigId(power_id);
            }
        } else {
            LOG_INFO(HW_GPU, "NX2_NPU no HTP perf infrastructure");
        }
    }

    Qnn_ContextHandle_t context = nullptr;
    t = Clock::now();
    rc = q->contextCreate(backend, device, nullptr, &context);
    LOG_INFO(HW_GPU, "NX2_NPU contextCreate rc={:#x} in {:.1f} ms", static_cast<u64>(rc), MsSince(t));

    if (context && q->contextFree) {
        q->contextFree(context, nullptr);
    }
    if (device && q->deviceFree) {
        q->deviceFree(device);
    }
    if (q->backendFree) {
        q->backendFree(backend);
    }
    if (logger && q->logFree) {
        q->logFree(logger);
    }
    LOG_INFO(HW_GPU, "NX2_NPU probe done in {:.1f} ms: {}", MsSince(start),
             rc == QNN_SUCCESS_CODE && device ? "THE NPU WORKS FROM EDEN" : "failed (see the lines above)");
}

} // namespace

void StartFromEnvironment() {
    static std::atomic<bool> started{false};
    const char* const value = std::getenv("EDEN_NX2_NPU_PROBE");
    if (value == nullptr || value[0] != '1' || started.exchange(true)) {
        return;
    }
    std::thread{[] {
        std::this_thread::sleep_for(std::chrono::seconds(5));
        Run();
    }}.detach();
}

} // namespace Nx2NpuProbe

#else

namespace Nx2NpuProbe {
void StartFromEnvironment() {}
} // namespace Nx2NpuProbe

#endif
