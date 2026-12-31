cmake_minimum_required(VERSION 3.16)
project(promenthus VERSION 0.9.0 LANGUAGES C)

set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)

# Optional sanitizers, e.g. -DPROMENTHUS_SANITIZE=address,undefined or thread
set(PROMENTHUS_SANITIZE "" CACHE STRING "Sanitizer specification (e.g. address,undefined or thread)")
if(PROMENTHUS_SANITIZE AND NOT MSVC)
    add_compile_options("-fsanitize=${PROMENTHUS_SANITIZE}" -fno-omit-frame-pointer -g)
    add_link_options("-fsanitize=${PROMENTHUS_SANITIZE}")
endif()

set(PROMENTHUS_SOURCES core/src/core.c)
if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    # /proc + statvfs implementation of host and process samplers
    list(APPEND PROMENTHUS_SOURCES core/src/collector_linux.c)
else()
    # Win32 implementation (host and top-processes are stubs on other platforms)
    list(APPEND PROMENTHUS_SOURCES core/src/collector.c)
endif()

add_library(promenthus-core SHARED ${PROMENTHUS_SOURCES})
target_include_directories(promenthus-core PUBLIC core/include)
target_compile_definitions(promenthus-core PRIVATE
    PROMENTHUS_BUILD
    PROMENTHUS_VERSION="${PROJECT_VERSION}"
)

set_target_properties(promenthus-core PROPERTIES
    OUTPUT_NAME "promenthus-core"
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}"
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}"
)
if(WIN32)
    set_target_properties(promenthus-core PROPERTIES PREFIX "")
    target_link_libraries(promenthus-core PRIVATE pdh psapi iphlpapi)
else()
    find_package(Threads REQUIRED)
    target_link_libraries(promenthus-core PRIVATE Threads::Threads)
endif()

enable_testing()
add_executable(promenthus-core-tests core/tests/test_core.c)
target_link_libraries(promenthus-core-tests PRIVATE promenthus-core)
add_test(NAME core-tests COMMAND promenthus-core-tests)

add_executable(promenthus-stress-tests core/tests/test_stress.c)
target_link_libraries(promenthus-stress-tests PRIVATE promenthus-core)
if(NOT WIN32)
    target_link_libraries(promenthus-stress-tests PRIVATE Threads::Threads)
endif()
add_test(NAME stress-tests COMMAND promenthus-stress-tests)
set_tests_properties(stress-tests PROPERTIES TIMEOUT 120)

option(PROMENTHUS_BUILD_BENCHMARKS "Build the native C benchmark executable" ON)
if(PROMENTHUS_BUILD_BENCHMARKS)
    add_executable(promenthus-bench benchmarks/bench_core.c)
    target_link_libraries(promenthus-bench PRIVATE promenthus-core)
    if(WIN32)
        target_link_libraries(promenthus-bench PRIVATE psapi)
    else()
        find_package(Threads REQUIRED)
        target_link_libraries(promenthus-bench PRIVATE Threads::Threads)
    endif()
endif()
