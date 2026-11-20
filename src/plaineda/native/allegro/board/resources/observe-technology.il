; Observe ordered membership by public stackup name, never cached source values.
(pedaRecord "inventory" (list "board_stackups"
  (foreach mapcar pedaStackup (axlXSectionGet nil 'stackups)
    (list pedaStackup (axlXSectionGet pedaStackup 'all)))))
(foreach pedaStackup (axlXSectionGet nil 'stackups)
  (foreach pedaLayer (axlXSectionGet pedaStackup 'all) (pedaObject pedaLayer)))
; Include actual Zone groups, their attributes, properties and boundary closure.
(pedaRecord "inventory" (list "board_zone_index" (axlDBGetDesign)->zone))
(foreach pedaZone (axlDBGetDesign)->zone
  (pedaObject pedaZone)
  (foreach pedaBoundary pedaZone->shapeBoundary (pedaObject pedaBoundary)))
; Observe active material table entries via axlMaterialGet (pure fields only, no handles).
(pedaRecord "inventory" (list "board_materials"
  (foreach mapcar pedaMaterial (axlMaterialGet 'all)
    (list "name" pedaMaterial->name
          "dielectric" pedaMaterial->dielectric
          "lossTangent" pedaMaterial->lossTangent
          "electricalConductivity" pedaMaterial->electricalConductivity
          "thermalConductivity" pedaMaterial->thermalConductivity))))
