select
    cast(concat(order_result.order_proc_id,'-',order_result.ord_date_real,'-',order_result.line) as {{ dbt.type_string() }}) as lab_result_id
from {{ source('epic','order_results') }} as order_result
