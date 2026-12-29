cmake_minimum_required(VERSION 3.16)
project(promenthus VERSION 0.5.0 LANGUAGES C)

set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)

add_library(promenthus-core SHARED core/src/core.c core/src/collector.c)
target_include_directories(promenthus-core PRIVATE core/include)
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
    target_link_libraries(promenthus-core PRIVATE pdh psapi)
endif()
